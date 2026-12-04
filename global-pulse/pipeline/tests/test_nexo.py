import json
import io
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from gp import daily, collect, config, publish
from gp.official import admit


class NexoTests(unittest.TestCase):
    def setUp(self):
        self.cutoff = datetime(2026, 10, 25, 5, tzinfo=timezone.utc)
        self.piece = dict(fuente_id='fed', url='https://www.federalreserve.gov/newsevents/pressreleases/example.htm', fecha_pub=self.cutoff.isoformat())

    def test_admission(self):
        self.assertTrue(admit(self.piece, self.cutoff))
        for changes in ({'fuente_id': 'bbc'}, {'url': 'https://federalreserve.gov.evil.org/x'},
                        {'url': 'https://evil.org/federalreserve.gov'}, {'fecha_pub': '2026-10-25'},
                        {'fecha_pub': (self.cutoff + timedelta(seconds=1)).isoformat()},
                        {'fecha_pub': (self.cutoff - timedelta(hours=24)).isoformat()},
                        {'fecha_pub': ''}):
            self.assertFalse(admit(dict(self.piece, **changes), self.cutoff))

    def test_reissued_nhc_calendar_is_not_a_daily_development(self):
        title = 'The Atlantic hurricane season runs from June 1st through November 30th.'
        piece = dict(fuente_id='noaa-nhc', url='https://www.nhc.noaa.gov/',
                     titulo=title, cuerpo=title)
        for seconds in (1, 15, 300):
            self.assertFalse(admit(dict(piece, fecha_pub=(self.cutoff - timedelta(seconds=seconds)).isoformat()),
                                   self.cutoff))
        advisory = dict(piece, url='https://www.nhc.noaa.gov/text/MIATCPAT1.shtml',
                        titulo='Tropical Cyclone Advisory', cuerpo='The center is issuing an advisory.',
                        fecha_pub=self.cutoff.isoformat())
        self.assertTrue(admit(advisory, self.cutoff))
        review = dict(advisory, url='https://www.nhc.noaa.gov/data/tcr/',
                      titulo='2026 Atlantic hurricane season summary')
        self.assertTrue(admit(review, self.cutoff))

    def test_atom_published_not_updated(self):
        feed = b'<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Official publication</title><published>2026-10-25T05:00:00Z</published><updated>2026-10-26T05:00:00Z</updated><link href="https://www.federalreserve.gov/item"/></entry></feed>'
        pieces = collect.parse_rss(feed, dict(id='fed', name='Fed', lang='en'))
        self.assertEqual(pieces[0]['fecha_pub'], '2026-10-25T05:00:00Z')

    def test_coverage_distinguishes_reachable_and_fresh(self):
        state = dict(fecha='2026-10-25', corte=self.cutoff.isoformat(),
                     inicio_ventana='2026-10-24T05:00:00+00:00', hechos=[], cobertura={
                         'old': dict(ok=True, recientes=0, ultima_publicacion='2026-09-20T05:00:00+00:00'),
                         'fresh': dict(ok=True, recientes=1, ultima_publicacion=self.cutoff.isoformat()),
                         'bad-date': dict(ok=True, recientes=0, ultima_publicacion=None),
                         'failed': dict(ok=False, recientes=0),
                     })
        md = daily.markdown(state)
        self.assertIn('| old | oficial | Sin publicaciones admitidas en 24 h | 0 |', md)
        self.assertIn('| fresh | oficial | Con publicaciones admitidas | 1 |', md)
        self.assertIn('| bad-date | oficial | Sin fecha verificable | 0 |', md)
        self.assertIn('| failed | oficial | No disponible | 0 |', md)

    def test_empty_and_pending_report(self):
        state = dict(fecha='2026-10-25', corte=self.cutoff.isoformat(), inicio_ventana='2026-10-24T05:00:00+00:00', hechos=[], cobertura={})
        pending = daily.markdown(state)
        self.assertEqual(pending.count(daily.NO_FACTS), 7)
        self.assertIn('análisis pendiente', pending)
        state['analisis'] = daily.analyze([])
        complete = daily.markdown(state)
        self.assertNotIn('análisis pendiente', complete)
        self.assertEqual(complete.count(daily.NO_MOVEMENT), 7)
        self.assertIn('"cadenas"', complete.split('\n---\n')[0])
        self.assertIn('## Metadatos del reporte', complete)
        for key in ('dimensiones_con_hechos', 'lugares', 'paises', 'entidades', 'temas', 'bucles_activos'):
            self.assertIn(key + ': []', complete)

    def test_analysis_rejects_unpublished_citations(self):
        fake = dict(resumen=['a', 'b', 'c'], flujos={n: dict(estado=daily.NO_MOVEMENT, texto='', hechos=[]) for n in daily.FLOWS},
                    bucles={n: dict(estado=daily.NO_MOVEMENT, texto='', hechos=[]) for n in daily.LOOPS}, senales=[], correcciones=[])
        fake['flujos']['Presión Climática'] = dict(estado='Con movimiento', texto='Unsupported', hechos=['unknown'])
        with patch.object(daily, 'ask', return_value=fake), self.assertRaises(ValueError):
            daily.analyze([dict(id='ev_1', dimension='clima')])

    def test_invalid_analysis_is_retried_with_feedback(self):
        with patch.object(daily, '_analyze_once', side_effect=[ValueError('missing evidence'), {'ok': True}]) as call:
            self.assertEqual(daily.analyze([{'id': 'ev_1'}]), {'ok': True})
            self.assertEqual(call.call_args.args[1], 'missing evidence')

    def test_publish_keeps_canonical_bytes_and_empty_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = dict(fecha='2026-10-25', corte=self.cutoff.isoformat(), analisis={}, cobertura={}, hechos=[])
            report = '# Pulso Global — 2026-10-25\n'
            with patch.object(config, 'DATA_DIR', root / 'data'), patch.object(config, 'APP_DATA_DIR', root / 'app'):
                out = publish.run([], 'live', 'api', {}, lambda _: None, report=report, state=state)
                self.assertEqual(out['reporte_markdown'], report)
                self.assertEqual((root / 'app' / '2026-10-25 — Pulso.md').read_bytes(), report.encode())
                self.assertEqual(out['meta']['schema'], '2.0')
                self.assertEqual(len(json.loads((root / 'app/history.json').read_text())['reportes']), 1)

    def test_media_and_cnn_publication_date(self):
        p = dict(self.piece, fuente_id='bbc-world', url='https://www.bbc.com/news/articles/test')
        self.assertTrue(admit(p, self.cutoff))
        self.assertFalse(admit(dict(p, url='https://fake-bbc.com/item'), self.cutoff))
        xml = b'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" xmlns:n="http://www.google.com/schemas/sitemap-news/0.9"><url><loc>https://www.cnn.com/article</loc><lastmod>2026-10-26T05:00:00Z</lastmod><n:news><n:publication_date>2026-10-25T05:00:00Z</n:publication_date><n:title>Published news</n:title></n:news></url></urlset>'
        item = collect.parse_rss(xml, dict(id='cnn', name='CNN', lang='en'))[0]
        self.assertEqual(item['fecha_pub'], '2026-10-25T05:00:00Z')

    def test_model_json_with_explanatory_prefix(self):
        self.assertEqual(daily.decode_json('Resultado:\n```JSON\n{"hechos": []}\n```'), {'hechos': []})
        with self.assertRaises(ValueError):
            daily.decode_json('No se entregó un objeto estructurado')

    def test_native_structured_result_without_text_block(self):
        response = {'status': 'completed', 'output': [
            {'type': 'function_call', 'name': 'entregar_resultado', 'arguments': '{\"hechos\": []}'}]}
        with patch.dict('os.environ', {'OPENAI_API_KEY': 'test-placeholder'}), patch(
                'urllib.request.urlopen', return_value=io.BytesIO(json.dumps(response).encode())):
            self.assertEqual(daily.ask('Return facts', []), {'hechos': []})


if __name__ == '__main__':
    unittest.main()
