"""Sauvegardes hebdomadaires : copies SQLite privées, séparées de data.db."""
import contextlib
import datetime as dt
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from test_dominis import app


class WeeklyAutoSaveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='Dominis auto-save ')
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.db = self.folder / 'data.db'
        self.db_patch = patch.object(app, 'DB', self.db)
        self.db_patch.start()
        self.addCleanup(self.db_patch.stop)
        self.preview_patch = patch.object(app, 'PREVIEW', False)
        self.preview_patch.start()
        self.addCleanup(self.preview_patch.stop)
        self.primary_missing_patch = patch.object(app, 'PRIMARY_DB_MISSING', False)
        self.primary_missing_patch.start()
        self.addCleanup(self.primary_missing_patch.stop)
        self.notice_patch = patch.object(app, 'AUTO_SAVE_NOTICE', None)
        self.notice_patch.start()
        self.addCleanup(self.notice_patch.stop)
        app.init_db()

    def add_full_data(self):
        with app.connect() as connection:
            sci_id = app.save_record(connection, {
                'kind': 'sci', 'data': {'name': 'SCI à sauvegarder', 'capital': 1200}
            })
            document_id = app.save_record(connection, {
                'kind': 'documents', 'sci': sci_id,
                'data': {'name': 'Statuts', 'filename': 'statuts.pdf',
                         'mime': 'application/pdf', 'blob': 'cGRmLWRlLXRlc3Q='}
            })
        return sci_id, document_id

    def set_settings(self, **values):
        with app.connect() as connection:
            preferences = app.settings(connection)
            preferences.update(values)
            connection.execute('UPDATE meta SET value=? WHERE key=\'settings\'',
                               (json.dumps(preferences),))

    def test_first_launch_writes_complete_sqlite_copy_without_switching_database(self):
        sci_id, document_id = self.add_full_data()
        primary_path = app.DB.resolve()
        saved = app.maybe_create_weekly_auto_save(dt.date(2026, 10, 14))

        self.assertEqual(saved.name, '2026-10-14-save.db')
        self.assertEqual(saved.parent, self.folder / 'auto-save')
        self.assertNotEqual(saved.resolve(), primary_path)
        self.assertEqual(app.DB.resolve(), primary_path)
        self.assertEqual(len(app.auto_save_files()), 1)
        self.assertEqual(saved.read_bytes()[:16], b'SQLite format 3\x00')

        backup = sqlite3.connect(saved)
        try:
            self.assertEqual(backup.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
            self.assertEqual(backup.execute('SELECT id FROM scis').fetchone()[0], sci_id)
            document = json.loads(backup.execute(
                'SELECT data FROM records WHERE id=? AND kind=\'documents\'', (document_id,)
            ).fetchone()[0])
            self.assertEqual(document['blob'], 'cGRmLWRlLXRlc3Q=')
            self.assertEqual(document['filename'], 'statuts.pdf')
        finally:
            backup.close()

        with app.connect() as primary:
            self.assertEqual(primary.execute('SELECT id FROM scis').fetchone()[0], sci_id)
            preferences = app.settings(primary)
            self.assertEqual(preferences['last_auto_save_week'], '2026-W42')
            self.assertTrue(preferences['weekly_auto_save'])

    def test_only_one_copy_per_iso_week_even_after_relaunch(self):
        first = app.maybe_create_weekly_auto_save(dt.date(2026, 10, 14))
        second = app.maybe_create_weekly_auto_save(dt.date(2026, 10, 18))
        self.assertIsNotNone(first)
        self.assertIsNone(second)
        self.assertEqual([p.name for p in app.auto_save_files()], ['2026-10-14-save.db'])

    def test_first_launch_later_in_week_uses_that_day_as_backup_date(self):
        saved = app.maybe_create_weekly_auto_save(dt.date(2026, 10, 22))
        self.assertEqual(saved.name, '2026-10-22-save.db')
        self.assertEqual(app.auto_save_week(dt.date(2026, 10, 22)), '2026-W43')

    def test_iso_week_year_boundary_does_not_create_a_second_copy(self):
        first = app.maybe_create_weekly_auto_save(dt.date(2026, 12, 28))
        second = app.maybe_create_weekly_auto_save(dt.date(2027, 1, 3))
        self.assertIsNotNone(first)
        self.assertIsNone(second)
        self.assertEqual(app.auto_save_week(dt.date(2026, 12, 28)), '2026-W53')
        self.assertEqual(app.auto_save_week(dt.date(2027, 1, 3)), '2026-W53')
        self.assertEqual(len(app.auto_save_files()), 1)

    def test_new_third_copy_removes_only_the_oldest_auto_save(self):
        folder = self.folder / 'auto-save'
        folder.mkdir()
        for day in ('2026-09-30', '2026-10-07'):
            (folder / f'{day}-save.db').write_bytes(b'old placeholder')
        safety_folder = self.folder / 'sauvegardes'
        safety_folder.mkdir()
        safety = safety_folder / 'dominis-safety.db'
        safety.write_bytes(b'keep')

        saved = app.maybe_create_weekly_auto_save(dt.date(2026, 10, 14))
        self.assertEqual(saved.name, '2026-10-14-save.db')
        self.assertEqual([p.name for p in app.auto_save_files()],
                         ['2026-10-07-save.db', '2026-10-14-save.db'])
        self.assertFalse((folder / '2026-09-30-save.db').exists())
        self.assertEqual(safety.read_bytes(), b'keep')

    def write_weekly_files(self, folder, *names):
        folder.mkdir(parents=True, exist_ok=True)
        for name in names:
            (folder / name).write_bytes(b'weekly placeholder')
        return folder

    def test_auto_save_report_is_dry_run_and_lists_ignored_entries(self):
        folder = self.write_weekly_files(
            self.folder / 'auto-save',
            '2026-09-16-save.db', '2026-09-23-save.db',
            '2026-09-30-save.db', '2026-10-07-save.db',
        )
        (folder / 'dominis-sauvegarde-2026-10-01.db').write_bytes(b'manual copy')
        archive = folder / 'ancienne-archive'
        archive.mkdir()
        link = folder / '2026-10-08-save.db'
        try:
            link.symlink_to(folder / '2026-10-07-save.db')
        except (OSError, NotImplementedError):
            link = None

        report = app.prune_auto_save_files(folder, keep=2, dry_run=True)
        self.assertTrue(report['dry_run'])
        self.assertEqual(report['deleted'], [])
        self.assertEqual(report['to_delete'], ['2026-09-16-save.db', '2026-09-23-save.db'])
        self.assertEqual(report['kept'], ['2026-09-30-save.db', '2026-10-07-save.db'])
        ignored = {item['name']: item['reason'] for item in report['ignored']}
        self.assertIn('dominis-sauvegarde-2026-10-01.db', ignored)
        self.assertIn('ancienne-archive', ignored)
        if link is not None:
            self.assertIn('lien symbolique', ignored[link.name])
        for name in report['to_delete']:
            self.assertTrue((folder / name).is_file())

    def test_auto_save_order_uses_embedded_date_before_mtime(self):
        folder = self.write_weekly_files(
            self.folder / 'auto-save', '2026-09-30-save.db', '2026-10-07-save.db')
        os.utime(folder / '2026-09-30-save.db', (2_000_000_000, 2_000_000_000))
        os.utime(folder / '2026-10-07-save.db', (1_000_000_000, 1_000_000_000))

        self.assertEqual(
            [path.name for path in app.auto_save_files(folder)],
            ['2026-09-30-save.db', '2026-10-07-save.db'],
        )
        report = app.auto_save_report(folder, keep=1)
        self.assertEqual(report['to_delete'], ['2026-09-30-save.db'])
        self.assertEqual(report['kept'], ['2026-10-07-save.db'])

    def test_prune_continues_after_a_locked_oldest_file(self):
        folder = self.write_weekly_files(
            self.folder / 'auto-save',
            '2026-09-16-save.db', '2026-09-23-save.db',
            '2026-09-30-save.db', '2026-10-07-save.db',
        )
        real_unlink = Path.unlink

        def locked_oldest(path, *args, **kwargs):
            if path.name == '2026-09-16-save.db':
                raise PermissionError('fichier verrouillé')
            return real_unlink(path, *args, **kwargs)

        with patch.object(Path, 'unlink', locked_oldest):
            report = app.prune_auto_save_files(folder, keep=2)
        self.assertEqual(report['deleted'], ['2026-09-23-save.db'])
        self.assertEqual([item['name'] for item in report['delete_errors']], ['2026-09-16-save.db'])
        self.assertEqual(report['remaining'], [
            '2026-09-16-save.db', '2026-09-30-save.db', '2026-10-07-save.db'])
        self.assertTrue((folder / '2026-09-16-save.db').is_file())

    def test_locked_oldest_file_does_not_invalidate_new_weekly_backup(self):
        folder = self.write_weekly_files(
            self.folder / 'auto-save',
            '2026-09-23-save.db', '2026-09-30-save.db', '2026-10-07-save.db',
        )
        real_unlink = Path.unlink

        def locked_oldest(path, *args, **kwargs):
            if path.name == '2026-09-23-save.db':
                raise PermissionError('fichier verrouillé')
            return real_unlink(path, *args, **kwargs)

        with patch.object(Path, 'unlink', locked_oldest):
            saved = app.maybe_create_weekly_auto_save(dt.date(2026, 10, 14))
        self.assertEqual(saved.name, '2026-10-14-save.db')
        self.assertTrue(saved.is_file())
        self.assertEqual([path.name for path in app.auto_save_files(folder)], [
            '2026-09-23-save.db', '2026-10-07-save.db', '2026-10-14-save.db'])
        self.assertEqual(app.AUTO_SAVE_PRUNE_REPORT['deleted'], ['2026-09-30-save.db'])
        self.assertEqual(
            [item['name'] for item in app.AUTO_SAVE_PRUNE_REPORT['delete_errors']],
            ['2026-09-23-save.db'],
        )
        with app.connect() as primary:
            self.assertEqual(app.settings(primary)['last_auto_save_week'], '2026-W42')

    def test_backup_folders_report_keeps_safety_copies_separate(self):
        weekly = self.write_weekly_files(
            self.folder / 'auto-save', '2026-09-30-save.db', '2026-10-07-save.db')
        safety = self.folder / 'sauvegardes'
        safety.mkdir()
        for name in (
            'dominis-20261001-120000-000001.db',
            'dominis-20261002-120000-000002.db',
            'dominis-sauvegarde-2026-10-03.db',
        ):
            (safety / name).write_bytes(b'123456789')
        (safety / 'note.txt').write_bytes(b'keep')

        report = app.backup_folders_report()
        self.assertEqual(report['safety']['count'], 3)
        self.assertEqual(report['safety']['total_size'], 27)
        self.assertEqual(report['safety']['keep'], 2)
        self.assertEqual(report['safety']['to_delete'], ['dominis-20261001-120000-000001.db'])
        self.assertEqual(report['safety']['kept'], [
            'dominis-20261002-120000-000002.db',
            'dominis-sauvegarde-2026-10-03.db',
        ])
        self.assertIn('deux copies reconnues', report['safety']['retention'])
        self.assertIn('sauvegardes/ uniquement', report['safety']['retention'])
        self.assertEqual([item['name'] for item in report['safety']['ignored']], ['note.txt'])

        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            app.print_backup_report(report)
        text = output.getvalue()
        self.assertIn('À supprimer lors de la prochaine rotation réussie : aucune', text)
        self.assertIn('dominis-20261001-120000-000001.db', text)
        self.assertNotIn('aucune purge automatique', text)
        # L'aperçu ne supprime rien, ni dans auto-save/ ni dans sauvegardes/.
        self.assertTrue((weekly / '2026-09-30-save.db').is_file())
        self.assertTrue((safety / 'dominis-20261001-120000-000001.db').is_file())

    def write_safety_files(self, folder, *names):
        folder.mkdir(parents=True, exist_ok=True)
        for name in names:
            (folder / name).write_bytes(b'safety placeholder')
        return folder

    def test_safety_retention_dry_run_only_targets_sauvegardes(self):
        safety = self.write_safety_files(
            self.folder / 'sauvegardes',
            'dominis-20261001-120000-000001.db',
            'dominis-20261002-120000-000002.db',
            'dominis-20261003-120000-000003.db',
        )
        (safety / 'note.txt').write_bytes(b'keep')
        archive = safety / 'archives'
        archive.mkdir()
        weekly = self.write_weekly_files(
            self.folder / 'auto-save',
            '2026-09-23-save.db', '2026-09-30-save.db', '2026-10-07-save.db')

        report = app.prune_safety_backup_files(safety, keep=2, dry_run=True)
        self.assertEqual(report['to_delete'], ['dominis-20261001-120000-000001.db'])
        self.assertEqual(report['deleted'], [])
        self.assertTrue((safety / 'dominis-20261001-120000-000001.db').is_file())

        report = app.prune_safety_backup_files(safety, keep=2)
        self.assertEqual(report['deleted'], ['dominis-20261001-120000-000001.db'])
        self.assertEqual([p.name for p in app.safety_backup_files(safety)], [
            'dominis-20261002-120000-000002.db',
            'dominis-20261003-120000-000003.db',
        ])
        self.assertEqual((safety / 'note.txt').read_bytes(), b'keep')
        self.assertTrue(archive.is_dir())
        # La rétention sauvegardes/ ne touche jamais auto-save/.
        self.assertEqual([p.name for p in app.auto_save_files(weekly)], [
            '2026-09-23-save.db', '2026-09-30-save.db', '2026-10-07-save.db'])

    def test_make_safety_backup_returns_to_two_recognised_copies(self):
        safety = self.write_safety_files(
            self.folder / 'sauvegardes',
            'dominis-20261001-120000-000001.db',
            'dominis-20261002-120000-000002.db',
        )
        (safety / 'note.txt').write_bytes(b'keep')
        weekly = self.write_weekly_files(
            self.folder / 'auto-save', '2026-10-07-save.db')
        primary_path = app.DB.resolve()

        created = app.make_safety_backup()

        self.assertTrue(created.is_file())
        self.assertEqual(created.parent, safety)
        self.assertEqual([p.name for p in app.safety_backup_files(safety)][-1], created.name)
        self.assertEqual(len(app.safety_backup_files(safety)), 2)
        self.assertFalse((safety / 'dominis-20261001-120000-000001.db').exists())
        self.assertTrue((safety / 'dominis-20261002-120000-000002.db').is_file())
        self.assertEqual((safety / 'note.txt').read_bytes(), b'keep')
        self.assertTrue((weekly / '2026-10-07-save.db').is_file())
        self.assertEqual(app.DB.resolve(), primary_path)
        self.assertEqual(app.SAFETY_PRUNE_REPORT['deleted'], ['dominis-20261001-120000-000001.db'])

    def test_locked_oldest_safety_copy_does_not_block_new_backup_or_other_deletions(self):
        folder = self.write_safety_files(
            self.folder / 'sauvegardes',
            'dominis-20261001-120000-000001.db',
            'dominis-20261002-120000-000002.db',
            'dominis-20261003-120000-000003.db',
        )
        real_unlink = Path.unlink

        def locked_oldest(path, *args, **kwargs):
            if path.name == 'dominis-20261001-120000-000001.db':
                raise PermissionError('fichier verrouillé')
            return real_unlink(path, *args, **kwargs)

        with patch.object(Path, 'unlink', locked_oldest):
            created = app.make_safety_backup()

        self.assertTrue(created.is_file())
        self.assertEqual(created.parent, folder)
        self.assertTrue((folder / 'dominis-20261001-120000-000001.db').is_file())
        self.assertEqual([item['name'] for item in app.SAFETY_PRUNE_REPORT['delete_errors']],
                         ['dominis-20261001-120000-000001.db'])
        self.assertIn('dominis-20261002-120000-000002.db', app.SAFETY_PRUNE_REPORT['deleted'])

    def test_missing_data_db_is_detected_from_safety_copies_without_opening_one(self):
        safety = self.write_safety_files(
            self.folder / 'sauvegardes', 'dominis-20261001-120000-000001.db')
        self.db.unlink()

        self.assertTrue(app.primary_db_has_recovery_copies())
        app.init_db()
        self.assertEqual(app.DB, self.db)
        self.assertTrue(self.db.is_file())
        self.assertNotEqual(app.DB.resolve(), (safety / 'dominis-20261001-120000-000001.db').resolve())

    def test_missing_and_non_directory_backup_folders_are_reported_safely(self):
        missing = self.folder / 'absent'
        report = app.auto_save_report(missing)
        self.assertFalse(report['exists'])
        self.assertEqual(report['files'], [])
        self.assertEqual(app.prune_auto_save_files(missing, dry_run=True)['deleted'], [])

        not_a_folder = self.folder / 'pas-un-dossier'
        not_a_folder.write_bytes(b'x')
        report = app.prune_auto_save_files(not_a_folder)
        self.assertEqual(report['deleted'], [])
        self.assertIn('pas un dossier', report['errors'][0]['error'])
        with self.assertRaises(ValueError):
            app.auto_save_report(missing, keep=-1)

    def test_weekly_switch_is_independent_from_existing_close_backup(self):
        self.set_settings(weekly_auto_save=False, auto_backup=True)
        self.assertIsNone(app.maybe_create_weekly_auto_save(dt.date(2026, 10, 14)))
        self.assertEqual(app.auto_save_files(), [])

        app.sync_exit()
        safety = list((self.folder / 'sauvegardes').glob('*.db'))
        self.assertEqual(len(safety), 1)
        self.assertEqual(app.auto_save_files(), [])

    def test_preview_never_creates_an_auto_save(self):
        with patch.object(app, 'PREVIEW', True):
            self.assertIsNone(app.maybe_create_weekly_auto_save(dt.date(2026, 10, 14)))
        self.assertEqual(app.auto_save_files(), [])

    def test_snapshot_failure_keeps_database_and_week_marker_unchanged(self):
        original_database = self.db.read_bytes()
        with patch.object(app, 'write_database_snapshot', side_effect=OSError('disk full')):
            with self.assertRaisesRegex(OSError, 'disk full'):
                app.maybe_create_weekly_auto_save(dt.date(2026, 10, 14))

        self.assertEqual(self.db.read_bytes(), original_database)
        self.assertEqual(app.auto_save_files(), [])
        with app.connect() as primary:
            self.assertEqual(app.settings(primary)['last_auto_save_week'], '')

    def test_missing_data_db_is_detected_but_auto_save_is_not_used_as_the_live_database(self):
        self.add_full_data()
        saved = app.maybe_create_weekly_auto_save(dt.date(2026, 10, 14))
        self.db.unlink()

        self.assertTrue(app.primary_db_has_recovery_copies())
        self.assertEqual(app.DB, self.db)
        app.init_db()
        self.assertEqual(app.DB, self.db)
        self.assertTrue(self.db.is_file())
        self.assertNotEqual(app.DB.resolve(), saved.resolve())
        self.assertFalse(app.primary_db_has_recovery_copies())

        # La récupération lit la copie comme source, mais réinjecte son contenu dans data.db.
        app.PRIMARY_DB_MISSING = True
        app.restore(saved.read_bytes())
        self.assertFalse(app.PRIMARY_DB_MISSING)
        self.assertEqual(app.DB.resolve(), self.db.resolve())
        with app.connect() as primary:
            self.assertEqual(primary.execute('SELECT count(*) FROM scis').fetchone()[0], 1)
        self.assertTrue(saved.is_file())


if __name__ == '__main__':
    unittest.main()
