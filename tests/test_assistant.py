"""Assistant IA : lecture seule technique, périmètre SCI, organisation.

Toutes les écritures passent par des bases temporaires ; l'inférence est
systématiquement simulée (aucun Ollama/Groq requis ni contacté).
"""
import importlib.util
import json
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / 'Dominis' / 'Dominis.py'
spec = importlib.util.spec_from_file_location('dominis', APP)
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)

HTML = app.HTML


def fake_inference(plan):
    def _fake(payload):
        return {'message': {'content': json.dumps(plan)}}
    return _fake


class AssistantBase(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db_patch = patch.object(app, 'DB', Path(self.temp.name) / 'data.db')
        self.db_patch.start()
        self.addCleanup(self.db_patch.stop)
        app.init_db()
        with app.connect() as c:
            self.sci_a = app.save_record(c, {'kind': 'sci', 'data': {'name': 'SCI A'}})
            self.sci_b = app.save_record(c, {'kind': 'sci', 'data': {'name': 'SCI B'}})

    def add_entry(self, sci, amount, label='Dépense test', date='2026-03-04'):
        with app.connect() as c:
            return app.save_record(c, {'kind': 'entries', 'sci': sci, 'data': {
                'label': label, 'date': date, 'amount': amount,
                'direction': 'Dépense', 'category': 'Travaux'}})

    def create_chat(self, scis=()):
        return app.assistant_post('/api/assistant/create', {'scis': list(scis)})

    def plan_query(self):
        return {'action': 'query', 'kind': 'entries',
                'filters': [{'field': 'direction', 'op': 'eq', 'value': 'Dépense'}],
                'metric': 'amount', 'group_by': '', 'sort': '', 'descending': False, 'text': ''}


class AssistantSecurityTests(AssistantBase):
    def test_readonly_connection_refuses_any_write(self):
        with self.assertRaises(Exception):
            with app.assistant_connect_ro() as c:
                c.execute("INSERT INTO scis VALUES('pirate','{}')")
                c.commit()

    def test_snapshot_excludes_blobs_and_respects_multi_scope(self):
        self.add_entry(self.sci_a, 100)
        self.add_entry(self.sci_b, 999)
        with app.connect() as c:
            app.save_record(c, {'kind': 'documents', 'sci': self.sci_a, 'data': {
                'name': 'Facture', 'filename': 'facture.pdf', 'blob': 'AAAA'}})
        only_a = app.assistant_snapshot([self.sci_a])
        self.assertEqual({r.get('societe') for r in only_a}, {'SCI A'})
        doc = [r for r in only_a if r['kind'] == 'documents'][0]
        for hidden in ('blob', 'photo', 'pdf_parts'):
            self.assertNotIn(hidden, doc)
        all_records = app.assistant_snapshot([])
        self.assertEqual({r.get('societe') for r in all_records}, {'SCI A', 'SCI B'})

    def test_plan_validation_is_a_strict_whitelist(self):
        self.add_entry(self.sci_a, 100)
        records = app.assistant_snapshot([])
        plan = self.plan_query()
        validated = app.assistant_validate_plan(plan, records)
        self.assertEqual(validated['metric'], 'amount')
        for mutate in (
                lambda p: p.update(action='delete'),
                lambda p: p.update(metric='blob'),
                lambda p: p.update(sort='blob'),
                lambda p: p.update(group_by='sci; DROP'),
                lambda p: p.update(filters=[{'field': 'blob', 'op': 'eq', 'value': 'x'}]),
                lambda p: p.update(filters=[{'field': 'label', 'op': 'contains', 'value': 'x'}] * 13)):
            bad = json.loads(json.dumps(plan)); mutate(bad)
            with self.assertRaises(ValueError):
                app.assistant_validate_plan(bad, records)

    def test_numbers_guard_rejects_invented_amounts(self):
        report = {'total': '1070.00', 'count': 3}
        allowed = app.assistant_allowed_numbers(report, 'total 2026')
        self.assertTrue(app.assistant_numbers_ok('Total 1 070,00 € en 2026, 3 résultats.', allowed))
        self.assertTrue(app.assistant_numbers_ok('1. Premier point\n2. Deuxième point', allowed))
        self.assertFalse(app.assistant_numbers_ok('Total 9999 €.', allowed))
        self.assertFalse(app.assistant_numbers_ok('En 2025, total 1 070 €.', allowed))

    def test_narrate_validates_streamed_numbers(self):
        app.ASSISTANT_CONTEXT.mode = 'local'
        report = {'type': 'query', 'total': '1070.00', 'count': 3, 'scope': 'SCI A'}
        emitted = []
        emit = lambda kind, data: emitted.append((kind, data))  # noqa: E731
        with patch.object(app, 'assistant_ollama_stream',
                          lambda payload, cancel=None: iter(['Le total est de ', '1 070,00 € ', 'en 2026.'])):
            text = app.assistant_narrate(report, 'total 2026', threading.Event(), emit)
        self.assertIn('1 070,00 €', text)
        self.assertTrue(any(kind == 'delta' for kind, _ in emitted))
        emitted.clear()
        with patch.object(app, 'assistant_ollama_stream',
                          lambda payload, cancel=None: iter(['Le total est de 9999 €, merci de votre patience, tout va bien.'])):
            self.assertIsNone(app.assistant_narrate(report, 'total 2026', threading.Event(), emit))

    def test_narrate_respects_cancellation(self):
        app.ASSISTANT_CONTEXT.mode = 'local'
        cancel = threading.Event(); cancel.set()
        with patch.object(app, 'assistant_ollama_stream',
                          lambda payload, cancel=None: iter(['texte'])):
            with self.assertRaises(ValueError):
                app.assistant_narrate({'type': 'query'}, 'question', cancel, lambda *a: None)


class AssistantOrganisationTests(AssistantBase):
    def test_create_scope_and_legacy_column(self):
        chat = self.create_chat()
        self.assertEqual(chat['scis'], [])
        self.assertFalse(chat['pinned'])
        self.assertEqual(chat['sci'], '')
        single = self.create_chat([self.sci_a])
        self.assertEqual(single['scis'], [self.sci_a])
        self.assertEqual(single['sci'], self.sci_a)
        multi = self.create_chat([self.sci_a, self.sci_b])
        self.assertEqual(multi['sci'], '')

    def test_pin_project_move_and_delete_keeps_conversations(self):
        chat = self.create_chat([self.sci_a])
        app.assistant_post('/api/assistant/pin', {'id': chat['id'], 'pinned': True})
        project = app.assistant_post('/api/assistant/project-create',
                                      {'title': 'Comptabilité annuelle', 'scis': [self.sci_a]})['projects'][0]
        app.assistant_post('/api/assistant/project-move', {'id': chat['id'], 'project': project['id']})
        listed = app.assistant_get('/api/assistant/chats', {})
        self.assertTrue(listed['chats'][0]['pinned'])
        self.assertEqual(listed['chats'][0]['project'], project['id'])
        app.assistant_post('/api/assistant/project-delete', {'id': project['id']})
        listed = app.assistant_get('/api/assistant/chats', {})
        self.assertEqual(listed['projects'], [])
        self.assertEqual(len(listed['chats']), 1)
        self.assertEqual(listed['chats'][0]['project'], '')

    def test_scope_tightening_after_history_is_refused_server_side(self):
        chat = self.create_chat([self.sci_a, self.sci_b])
        with app.connect() as c:
            c.execute('INSERT INTO assistant_messages VALUES(?,?,?,?,?,?,?)',
                      ('m1', chat['id'], 'user', 'Question', '{}', 'done', app.now()))
        with self.assertRaises(ValueError):
            app.assistant_post('/api/assistant/scope', {'id': chat['id'], 'scis': [self.sci_a]})
        widened = app.assistant_post('/api/assistant/scope', {'id': chat['id'], 'scis': []})
        self.assertEqual(widened['scis'], [])

    def test_delete_chat_removes_org_metadata(self):
        chat = self.create_chat([self.sci_a])
        app.assistant_post('/api/assistant/delete', {'id': chat['id']})
        with app.connect() as c:
            self.assertNotIn(chat['id'], app.assistant_org(c)['chats'])


class AssistantConfigTests(AssistantBase):
    def test_recommended_model_and_config_validation(self):
        self.assertEqual(app.ASSISTANT_RECOMMENDED_MODEL, 'qwen3:4b-instruct-2507-q4_K_M')
        cfg = app.assistant_config()
        self.assertEqual(cfg['model'], 'qwen3:4b-instruct-2507-q4_K_M')
        self.assertEqual(app.assistant_validate_config({'model': 'pas de modèle !', 'num_ctx': 999})['num_ctx'], 8192)
        self.assertEqual(app.assistant_validate_config({'model': 'qwen3:4b'})['model'], 'qwen3:4b')

    def test_model_config_route_and_status_detection(self):
        def fake_ollama(path, payload=None, timeout=90):
            return {'models': [{'name': 'qwen3:4b-instruct-2507-q4_K_M', 'size': 2500000000,
                                'details': {'parameterSize': '4.0B', 'quantizationLevel': 'Q4_K_M'}}]}
        with patch.object(app, 'assistant_ollama', fake_ollama):
            status = app.assistant_status()
            self.assertTrue(status['reachable'])
            self.assertTrue(status['ready'])
            self.assertTrue(status['recommended_installed'])
            self.assertEqual(status['models'][0]['quantization'], 'Q4_K_M')
        saved = app.assistant_post('/api/assistant/model-config', {'num_ctx': 4096})
        self.assertEqual(saved['config']['num_ctx'], 4096)
        with self.assertRaises(ValueError):
            app.assistant_post('/api/assistant/model-config', {'model': 'modèle invalide !'})
        reset = app.assistant_post('/api/assistant/model-config', {'reset': True})
        self.assertEqual(reset['config'], app.ASSISTANT_DEFAULT_CONFIG)

    def test_extract_text_types(self):
        text, _ = app.assistant_extract_text('Bonjour\nligne 2'.encode('utf-8'), 'note.txt')
        self.assertIn('ligne 2', text)
        with self.assertRaises(ValueError):
            app.assistant_extract_text(b'\x89PNG\r\n\x1a\nxxxx', 'capture.png')
        with self.assertRaises(ValueError):
            app.assistant_extract_text(b'???', 'archive.zip')


class AssistantSendFlowTests(AssistantBase):
    def send(self, chat_id, text, **extra):
        payload = {'id': chat_id, 'text': text, 'mode': 'local',
                   'request_id': 'req-' + app.uuid.uuid4().hex[:20]}
        payload.update(extra)
        return app.assistant_send(payload)

    def test_send_computes_deterministically_and_never_mutates_patrimony(self):
        self.add_entry(self.sci_a, 100)
        self.add_entry(self.sci_b, 999)
        chat = self.create_chat([self.sci_a])
        with app.connect() as c:
            before = c.execute('SELECT count(*) FROM records').fetchone()[0]
        with patch.object(app, 'assistant_inference', fake_inference(self.plan_query())):
            result = self.send(chat['id'], 'total des dépenses 2026')
        with app.connect() as c:
            after = c.execute('SELECT count(*) FROM records').fetchone()[0]
        self.assertEqual(before, after)
        assistant_msg = [m for m in result['messages'] if m['role'] == 'assistant'][0]
        self.assertEqual(assistant_msg['report']['total'], '100.0')
        self.assertEqual(assistant_msg['report']['count'], 1)
        self.assertTrue(assistant_msg['content'].startswith('1 résultat(s)'))
        self.assertEqual(result['title'], 'total des dépenses 2026')

    def test_send_stream_narrates_with_validated_numbers(self):
        self.add_entry(self.sci_a, 100, date='2026-01-15')
        chat = self.create_chat([self.sci_a])
        events = []
        with patch.object(app, 'assistant_inference', fake_inference(self.plan_query())), \
                patch.object(app, 'assistant_ollama_stream',
                             lambda payload, cancel=None: iter(['Le total des dépenses est de ', '100 € ', 'en 2026.'])):
            result = app.assistant_send(
                {'id': chat['id'], 'text': 'total des dépenses 2026', 'mode': 'local',
                 'request_id': 'req-stream-000001'}, emit=lambda k, d: events.append((k, d)))
        assistant_msg = [m for m in result['messages'] if m['role'] == 'assistant'][0]
        self.assertIn('100 €', assistant_msg['content'])
        self.assertTrue(any(k == 'status' for k, _ in events))
        self.assertTrue(any(k == 'delta' for k, _ in events))

    def test_attachments_are_context_only_and_not_persisted(self):
        self.add_entry(self.sci_a, 42)
        chat = self.create_chat([self.sci_a])
        seen = {}

        def capturing(payload):
            seen['payload'] = payload
            return {'message': {'content': json.dumps(self.plan_query())}}

        chat2 = self.create_chat([self.sci_a])
        with patch.object(app, 'assistant_inference', capturing):
            result = self.send(chat2['id'], 'analyse cette pièce',
                               attachments=[{'name': 'note.txt', 'text': 'Contenu temporaire 42'}])
        contents = [m.get('content', '') for m in seen['payload']['messages']]
        self.assertTrue(any('Pièce jointe' in c and 'Contenu temporaire' in c for c in contents))
        user_msg = [m for m in result['messages'] if m['role'] == 'user'][0]
        self.assertEqual(user_msg['report'].get('attachments'), ['note.txt'])
        self.assertNotIn('Contenu temporaire', json.dumps(user_msg['report']))

    def test_regenerate_reuses_last_question_without_duplicate(self):
        self.add_entry(self.sci_a, 7)
        chat = self.create_chat([self.sci_a])
        with patch.object(app, 'assistant_inference', fake_inference(self.plan_query())):
            first = self.send(chat['id'], 'total ?')
            second = self.send(first['id'], 'total ?', regenerate=True)
        users = [m for m in second['messages'] if m['role'] == 'user']
        assistants = [m for m in second['messages'] if m['role'] == 'assistant']
        self.assertEqual(len(users), 1)
        self.assertEqual(len(assistants), 1)
        self.assertEqual(assistants[0]['report']['total'], '7.0')

    def test_api_mode_without_key_is_refused(self):
        chat = self.create_chat()
        patcher = patch.object(app, 'ASSISTANT_API_KEY', '')
        patcher.start(); self.addCleanup(patcher.stop)
        with self.assertRaises(ValueError):
            app.assistant_send({'id': chat['id'], 'text': 'bonjour', 'mode': 'api',
                                'request_id': 'req-api-0000001'})


class AssistantInterfaceTests(unittest.TestCase):
    def test_new_layout_hooks(self):
        self.assertIn('assistant-header-title', HTML)
        self.assertIn('function assistantMarkdown(', HTML)
        self.assertIn('/api/assistant/send-stream', HTML)
        self.assertIn("['loyers','Locataires']", HTML)
        self.assertIn('qwen3:4b-instruct-2507-q4_K_M', HTML)
        self.assertNotIn('Groq → Local', HTML)
        self.assertIn('Entrée pour envoyer', HTML)


if __name__ == '__main__':
    unittest.main()
