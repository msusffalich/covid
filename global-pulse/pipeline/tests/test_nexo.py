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

    def test_alternative_sources_keep_attribution_and_dates(self):
        from gp.official import BY_ID
        self.assertTrue(BY_ID['un-geneva']['transversal'])
        self.assertEqual(BY_ID['fsb']['dimension'], 'finanzas')
        self.assertEqual(BY_ID['rtve-world']['tipo'], 'medio')
        for src, host, stamp in (
            ('un-geneva', 'www.ungeneva.org', 'Sun, 25 Oct 2026 06:00:00 CET'),
            ('un-geneva', 'www.ungeneva.org', 'Sat, 24 Oct 2026 07:30:00 CEST'),
            ('fsb', 'www.fsb.org', 'Sun, 25 Oct 2026 05:00:00 +0000'),
            ('rtve-world', 'www.rtve.es', 'Sun, 25 Oct 2026 04:00:00 GMT'),
        ):
            def item(domain):
                return f'<item><title>Publication</title><link>https://{domain}/item</link><pubDate>{stamp}</pubDate></item>'
            feed = ('<rss><channel>' + item(host) + item('example.org') + '</channel></rss>').encode()
            valid, wrong_host = collect.parse_rss(feed, BY_ID[src])
            self.assertEqual(valid['fuente'], BY_ID[src]['name'])
            self.assertTrue(admit(valid, self.cutoff))
            self.assertFalse(admit(wrong_host, self.cutoff))
            self.assertFalse(admit(dict(valid, fecha_pub='2026-10-25'), self.cutoff))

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
        value = {'hechos': {d: [] for d in daily.DIMENSIONS}}
        response = {'status': 'completed', 'output': [
            {'type': 'function_call', 'name': 'entregar_resultado', 'arguments': json.dumps(value)}]}
        with patch.dict('os.environ', {'OPENAI_API_KEY': 'test-placeholder'}), patch(
                'urllib.request.urlopen', return_value=io.BytesIO(json.dumps(response).encode())):
            self.assertEqual(daily.ask('Return facts', daily.selection_input([])), value)


    def test_routing_preserves_specialized_news_and_provenance(self):
        def piece(i, source):
            return dict(self.piece, id=i, fuente_id=source, titulo='Title', cuerpo='Body', fuente=source,
                        url=self.piece['url'] + '/' + i)
        pieces = [piece('ev_noaa', 'noaa'), piece('ev_oai', 'openai'),
                  piece('ev_bbc', 'bbc-tech'), dict(piece('ev_world', 'bbc-world'), titulo='Ceasefire agreement')]
        def row(i):
            return dict(id=i, titulo={'es': 'Título', 'en': 'Title'},
                        sintesis={'es': 'Síntesis', 'en': 'Summary'}, impacto=60,
                        lugares=[], paises=[], entidades=[], temas=[],
                        referencia={'url': 'https://invalid.example'})
        result = {'hechos': {d: [] for d in daily.DIMENSIONS}}
        result['hechos']['clima'] = [row('ev_noaa')]
        result['hechos']['tecnologia'] = [row('ev_oai'), row('ev_bbc')]
        result['hechos']['geopolitica'] = [row('ev_bbc'), row('ev_unknown'), row('ev_world')]
        with tempfile.TemporaryDirectory() as tmp, patch.object(config, 'DATA_DIR', Path(tmp)), patch.object(
                daily, 'ask', return_value=result) as ask, patch.object(
                    daily, 'respond', return_value=json.dumps({i: True for i in ('ev_noaa', 'ev_oai', 'ev_bbc', 'ev_world')})):
            facts = daily.facts_for(pieces)
            payload = ask.call_args.args[1]
            self.assertEqual([p['id'] for p in payload['por_dimension']['clima']['especializadas']], ['ev_noaa'])
            self.assertEqual([p['id'] for p in payload['por_dimension']['tecnologia']['especializadas']], ['ev_oai', 'ev_bbc'])
            self.assertEqual([p['id'] for p in payload['por_dimension']['geopolitica']['generales']], ['ev_world'])
            self.assertEqual({f['id']: f['dimension'] for f in facts}, {
                'ev_noaa': 'clima', 'ev_oai': 'tecnologia', 'ev_bbc': 'tecnologia', 'ev_world': 'geopolitica'})
            self.assertTrue(all(f['referencia']['url'] == self.piece['url'] + '/' + f['id'] for f in facts))
            self.assertEqual(daily.facts_for(pieces), facts)
            self.assertEqual(ask.call_count, 1)

    def test_audit_drops_a_verifiable_id_with_unrelated_claim(self):
        facts = [dict(id='ev_fed', dimension='finanzas', titulo={'es': 'Meta', 'en': 'Meta'},
                      sintesis={'es': 'Meta anunció cambios', 'en': 'Meta announced changes'})]
        source = dict(self.piece, fuente='Fed', titulo='Approval of First Bancorp', cuerpo='Order of the Board')
        with patch.object(daily, 'respond', return_value='{"ev_fed":false}') as audit:
            self.assertEqual(daily.audit_facts(facts, {'ev_fed': source}), [])
            proposal = json.loads(audit.call_args.args[1])['ev_fed']
            self.assertEqual(proposal['documento_citado']['titulo'], source['titulo'])
            self.assertEqual(proposal['afirmacion']['titulo']['es'], 'Meta')
        with patch.object(daily, 'respond', return_value='{}'), self.assertRaises(ValueError):
            daily.audit_facts(facts, {'ev_fed': source})

    def test_replay_keeps_original_cutoff_after_facts_revision(self):
        class Frozen(datetime):
            @classmethod
            def now(cls, tz=None):
                return Frozen(2026, 10, 25, 10, tzinfo=tz)
        state = dict(fecha='2026-10-25', corte=self.cutoff.isoformat(),
                     inicio_ventana=(self.cutoff - timedelta(days=1)).isoformat(),
                     cobertura={}, piezas=[self.piece], hechos=[], publicado=True,
                     hechos_listos=True, analisis={'old': True},
                     analisis_revision=daily.ANALYSIS_REVISION,
                     politica_fuentes=daily.SOURCE_POLICY, fuentes_revision=daily.COLLECTION_REVISION)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            checkpoint = root / 'checkpoints/2026-10-25.json'
            daily.atomic(checkpoint, state)
            with patch.object(config, 'DATA_DIR', root), patch.object(config, 'VAULT_DIR', root / 'vault'), patch.object(
                    daily, 'datetime', Frozen), patch.object(collect, 'collect_rss') as collect_live, patch.object(
                    daily, 'facts_for', return_value=[{'fresh': True}]) as select, patch.object(
                    daily, 'analyze', return_value={}) as analyze, patch.object(daily, 'markdown', return_value='report'), patch.object(
                    daily, 'nodes_for', return_value=[]), patch.object(publish, 'run', return_value={'new': True}):
                self.assertEqual(daily.run(log=lambda _: None), {'new': True})
                collect_live.assert_not_called()
                select.assert_called_once_with(state['piezas'])
                analyze.assert_called_once_with([{'fresh': True}])
            updated = json.loads(checkpoint.read_text())
            self.assertEqual(updated['corte'], state['corte'])
            self.assertEqual(updated['hechos_revision'], daily.FACTS_REVISION)
            self.assertTrue(updated['publicado'])
            self.assertEqual(len(list((checkpoint.parent / 'versiones').glob('*.json'))), 1)


    def test_immigration_agency_name_is_not_supply_chain_evidence(self):
        p = dict(self.piece, id='ev_ice', fuente_id='france24', fuente='France 24',
                 titulo='Piden investigar el incidente con un migrante hondureño',
                 cuerpo='Servicio de Inmigración y Control de Aduanas intervino.')
        groups = daily.selection_input([p])['por_dimension']
        self.assertEqual(groups['cadenas']['generales'], [])
        self.assertEqual(groups['demografia']['generales'][0]['id'], p['id'])
        tariff = dict(p, titulo='Aduanas anuncia nuevos controles de importación')
        self.assertGreater(daily.topic_score(tariff, 'cadenas'), 0)

    def test_duplicate_id_is_audited_in_both_dimensions_before_assignment(self):
        p = dict(self.piece, id='ev_mixed', fuente_id='france24', fuente='France 24',
                 titulo='Arancel y reglas para migrantes', cuerpo='Dos posibles temas.')
        row = dict(id=p['id'], titulo={'es': 'Caso', 'en': 'Case'},
                   sintesis={'es': 'Síntesis', 'en': 'Summary'}, impacto=70,
                   lugares=[], paises=[], entidades=[], temas=[])
        groups = {d: [] for d in daily.DIMENSIONS}
        groups['cadenas'] = groups['demografia'] = [row]
        with tempfile.TemporaryDirectory() as tmp, patch.object(config, 'DATA_DIR', Path(tmp)), patch.object(
                daily, 'ask', return_value={'hechos': groups}), patch.object(
                    daily, 'respond', return_value='{"ev_mixed_cadenas":false,"ev_mixed_demografia":true}'):
            self.assertEqual([f['dimension'] for f in daily.facts_for([p])], ['demografia'])

    def test_same_declaration_in_two_outlets_is_one_event(self):
        common = dict(self.piece, cuerpo='Jonathan Reynolds advierte del acceso a modelos.')
        bbc = dict(common, fuente_id='bbc-business', titulo='Business secretary warns against laws to slow AI development')
        guardian = dict(common, fuente_id='guardian', titulo='New law to regulate AI rejected', url='https://guardian.example/news')
        self.assertEqual(daily.allowed_dimensions(bbc), {'tecnologia'})
        first = dict(id='ev_bbc', dimension='tecnologia', entidades=['Jonathan Reynolds'])
        second = dict(first, id='ev_guardian')
        for duplicate, count in ((True, 1), (False, 2)):
            with patch.object(daily, 'respond', return_value=json.dumps({'pair_0': duplicate})):
                self.assertEqual(len(daily.unique_events(
                    [first, second], {'ev_bbc': bbc, 'ev_guardian': guardian})), count)

    def test_summary_uses_only_published_facts_even_with_stale_analysis(self):
        fact = dict(id='ev_verified', titulo={'es': 'Titular verificado'}, sintesis={'es': 'Resumen citado'},
                    impacto=70, dimension='demografia', referencia={'fuente': 'Medio', 'fecha_pub': 'hoy',
                        'url': 'https://example.com'}, lugares=[], paises=[], entidades=[], temas=[])
        state = dict(fecha='2026-12-06', corte=self.cutoff.isoformat(), inicio_ventana='ayer',
                     hechos=[fact], cobertura={}, analisis={'resumen': ['Afirmación FAO no respaldada']})
        md = daily.markdown(state)
        self.assertIn('Titular verificado ([Medio](#ev_verified))', md)
        self.assertNotIn('Afirmación FAO no respaldada', md)


if __name__ == '__main__':
    unittest.main()
