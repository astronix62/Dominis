"""Calculs de la vue d'ensemble (trésorerie, flux, patrimoine).

Les indicateurs sont calculés dans l'interface. Ces tests exécutent réellement
le bloc de calcul extrait de `Dominis.py` avec Node.js : ils reproduisent le
cas signalé d'un « solde calculé à ce jour » bloqué à 0 € malgré des mouvements.
"""
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_dominis import app


def calculation_block():
    # v0.1.8 : paid() s'appuie sur l'index recordsIndex(), défini juste avant.
    anchor = 'let dataIndex=null;'
    start = app.HTML.index(anchor) if anchor in app.HTML else app.HTML.index('function paid(c){')
    end = app.HTML.index('async function api(', start)
    block = app.HTML[start:end]
    # Le harnais fige today()/yr() : retirer les définitions du bloc extrait
    # pour éviter les redéclarations, leurs versions réelles couvrent ce span.
    block = re.sub(r'^const today=.*$', '', block, flags=re.MULTILINE)
    block = re.sub(r'^const yr=.*$', '', block, flags=re.MULTILINE)
    return block


def entry(ident, sci, date, amount, direction='Recette', **extra):
    return {'id': ident, 'sci': sci, 'kind': 'entries', 'date': date,
            'amount': amount, 'direction': direction, 'label': 'Mouvement ' + ident,
            **extra}


def sci(ident, name, opening=0, opening_date='2026-01-01', **extra):
    return {'id': ident, 'name': name, 'opening': opening,
            'opening_date': opening_date, **extra}


def lease_record(ident, sci_id, property_id, start, end, status='Actif'):
    return {'id': ident, 'sci': sci_id, 'kind': 'leases', 'tenant': 'Locataire ' + ident,
            'property_id': property_id, 'start': start, 'end': end, 'status': status}


@unittest.skipUnless(shutil.which('node'), 'Node.js est nécessaire pour exécuter les calculs de l’interface')
class CalculationTests(unittest.TestCase):
    def metrics(self, scis, records, calls=()):
        block = calculation_block()
        # v0.1.8 : le bloc extrait définit déjà rows() via recordsIndex().
        rows_stub = '' if 'function rows(' in block else \
            "const rows=(kind,sci)=>S.records.filter(r=>r.kind===kind&&(!sci||r.sci===sci));\n"
        source = """
const S = %s;
%sconst today=()=>'2026-10-20';
const yr=()=>true;
%s
const leaseAlert=end=>{let a=leaseExpiryAlert({start:'2023-01-15',end,status:'Actif'});return a?a.level:null;};
const out={total:metrics(),pers:S.scis.map(s=>metrics(s.id)),leaseAlerts:{expired:leaseAlert('2026-09-30'),twoMonths:leaseAlert('2026-11-30'),threeMonths:leaseAlert('2026-12-31'),later:leaseAlert('2027-03-31')},leaseDuration:leaseDurationLabel({start:'2023-01-15',end:'2026-04-20'})};
console.log(JSON.stringify(out));
""" % (json.dumps({'scis': scis, 'records': list(records) + list(calls),
                 'settings': {'year': 'all'}}, ensure_ascii=False),
       rows_stub, block)
        with tempfile.NamedTemporaryFile('w', suffix='.js', delete=False, encoding='utf-8') as f:
            f.write(source)
            path = f.name
        try:
            result = subprocess.run(['node', path], capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)
        finally:
            Path(path).unlink(missing_ok=True)

    def test_zero_opening_still_counts_imported_history(self):
        # SCI créée le jour même (solde initial 0) puis historique importé :
        # le solde affichait 0 € quel que soit le nombre de mouvements.
        out = self.metrics(
            [sci('a', 'SCI Test 0', opening=0, opening_date='2026-10-20')],
            [entry('e1', 'a', '2025-03-05', 1000),
             entry('e2', 'a', '2025-04-05', 1000),
             entry('e3', 'a', '2026-02-05', 1000)])
        metrics = out['total']
        self.assertEqual(metrics['cash'], 3000)
        self.assertEqual(metrics['cashSkipped'], 0)
        self.assertEqual(metrics['income'], 3000)
        self.assertEqual(metrics['expense'], 0)

    def test_declared_opening_anchors_the_balance(self):
        out = self.metrics(
            [sci('b', 'SCI Horizon', opening=500, opening_date='2026-01-10')],
            [entry('e1', 'b', '2026-01-05', 100),      # déjà compris dans le solde initial
             entry('e2', 'b', '2026-01-15', 200),
             entry('e3', 'b', '2027-01-01', 999),      # postérieur à ce jour
             entry('e4', 'b', '2026-02-01', 50, direction='Dépense')])
        metrics = out['total']
        self.assertEqual(metrics['cash'], 650)          # 500 + 200 - 50
        self.assertEqual(metrics['cashSkipped'], 1)
        self.assertEqual(metrics['income'], 1299)
        self.assertEqual(metrics['expense'], 50)

    def test_cash_is_rounded_to_cents(self):
        out = self.metrics(
            [sci('c', 'SCI Cents', opening=0, opening_date='2026-01-01')],
            [entry('e1', 'c', '2026-01-02', 0.1), entry('e2', 'c', '2026-01-03', 0.2)])
        self.assertEqual(out['total']['cash'], 0.3)

    def test_overview_totals_match_their_details(self):
        scis = [sci('d', 'SCI A', opening=100), sci('e', 'SCI B', opening=0, opening_date='2026-10-20')]
        records = [
            entry('e1', 'd', '2026-01-02', 1000),
            entry('e2', 'd', '2026-01-03', 400, direction='Dépense'),
            entry('e3', 'e', '2025-12-31', 250),
            {'id': 'p1', 'sci': 'd', 'kind': 'properties', 'name': 'Bien 1', 'value': 300000, 'status': 'Loué'},
            {'id': 'p2', 'sci': 'e', 'kind': 'properties', 'name': 'Bien 2', 'value': 200000, 'status': 'Vacant'},
            {'id': 'l1', 'sci': 'd', 'kind': 'loans', 'name': 'Prêt', 'balance': 125000},
        ]
        out = self.metrics(scis, records)
        total = out['total']
        self.assertEqual(total['value'], 500000)
        self.assertEqual(total['properties'], 2)
        self.assertEqual(total['occupied'], 1)
        self.assertEqual(total['debt'], 125000)
        self.assertEqual(total['income'], 1250)
        self.assertEqual(total['expense'], 400)
        self.assertEqual(total['cash'], 950)            # (100 + 1000 - 400) + 250
        self.assertEqual(out['pers'][0]['cash'], 700)
        self.assertEqual(out['pers'][1]['cash'], 250)

    def test_lease_duration_and_expiry_alert_thresholds(self):
        out = self.metrics([sci('occ', 'SCI Baux')], [])
        self.assertEqual(out['leaseAlerts'], {
            'expired': 'expired', 'twoMonths': '2m', 'threeMonths': '3m', 'later': None})
        self.assertEqual(out['leaseDuration'], '3 ans 3 mois 5 jours')

    def test_occupancy_uses_declared_status_for_single_lot_without_covering_lease(self):
        # Un appartement déclaré « Loué » reste compté occupé même si son bail
        # papier est expiré : l'alerte de bail signale séparément la
        # régularisation. Pour un immeuble de plusieurs lots, en revanche, le
        # seul statut ne prouve pas que tous les lots sont occupés.
        records = [
            {'id': 'p1', 'sci': 'occ', 'kind': 'properties', 'name': 'Expiré', 'status': 'Loué', 'locaux': 1},
            {'id': 'p2', 'sci': 'occ', 'kind': 'properties', 'name': 'Immeuble à venir', 'status': 'Loué', 'locaux': 2},
            lease_record('l1', 'occ', 'p1', '2023-01-01', '2026-01-01'),
            lease_record('l2', 'occ', 'p2', '2027-01-01', '2030-01-01', status='À venir'),
        ]
        out = self.metrics([sci('occ', 'SCI Occupation')], records)['total']
        self.assertEqual(out['occupied'], 1)
        self.assertEqual(out['occupiedLots'], 1)
        self.assertEqual(out['totalLots'], 3)
        self.assertEqual(out['occupancyRate'], 33.33)
        self.assertEqual(out['occupancyDeclaredFallbackProperties'], 1)

    def test_occupancy_all_declared_single_lots_reach_100_percent(self):
        records = []
        for i in range(10):
            records.append({'id': f'p{i}', 'sci': 'occ', 'kind': 'properties',
                            'name': f'Bien {i}', 'status': 'Loué', 'locaux': 1})
        # Neuf baux couvrent la date ; le dixième bien reste déclaré loué.
        for i in range(9):
            records.append(lease_record(f'l{i}', 'occ', f'p{i}', '2026-01-01', '2027-01-01'))
        records.append(lease_record('l9', 'occ', 'p9', '2023-01-01', '2026-01-01'))
        out = self.metrics([sci('occ', 'SCI Occupation')], records)['total']
        self.assertEqual(out['occupiedLots'], 10)
        self.assertEqual(out['totalLots'], 10)
        self.assertEqual(out['occupancyRate'], 100)

    def test_occupancy_reports_covering_leases_not_attached_to_a_property(self):
        records = [
            {'id': 'p1', 'sci': 'occ', 'kind': 'properties', 'name': 'Vacant', 'status': 'Vacant', 'locaux': 1},
            lease_record('l1', 'occ', 'bien-absent', '2026-01-01', '2027-01-01'),
        ]
        out = self.metrics([sci('occ', 'SCI Occupation')], records)['total']
        self.assertEqual(out['occupiedLots'], 0)
        self.assertEqual(out['occupancyRate'], 0)
        self.assertEqual(out['occupancyUnlinkedCoveringLeases'], 1)

    def test_occupancy_counts_covering_leases_by_lot_and_caps_overbooking(self):
        records = [
            {'id': 'p1', 'sci': 'occ', 'kind': 'properties', 'name': 'Trois lots', 'status': 'Vacant', 'locaux': 3},
            {'id': 'p2', 'sci': 'occ', 'kind': 'properties', 'name': 'Un lot', 'status': 'Vacant', 'locaux': 1},
            lease_record('l1', 'occ', 'p1', '2026-01-01', '2027-01-01'),
            lease_record('l2', 'occ', 'p1', '2026-01-01', ''),
            lease_record('l3', 'occ', 'p2', '2026-01-01', '2027-01-01'),
            lease_record('l4', 'occ', 'p2', '2026-01-01', '2027-01-01'),
        ]
        out = self.metrics([sci('occ', 'SCI Occupation')], records)['total']
        self.assertEqual(out['occupied'], 2)
        self.assertEqual(out['occupiedLots'], 3)
        self.assertEqual(out['totalLots'], 4)
        self.assertEqual(out['occupancyRate'], 75)
        self.assertEqual(out['occupancyOverbookedProperties'], 1)

    def test_occupancy_without_property_is_null_not_zero_percent(self):
        out = self.metrics([sci('occ', 'SCI Vide')], [])['total']
        self.assertEqual(out['properties'], 0)
        self.assertEqual(out['totalLots'], 0)
        self.assertIsNone(out['occupancyRate'])

    def test_overdue_calls_use_recorded_payments(self):
        records = [entry('e1', 'f', '2026-02-06', 200, call_id='c1')]
        calls = [{'id': 'c1', 'sci': 'f', 'kind': 'calls', 'lease_id': 'l',
                  'period': '2026-02', 'due': '2026-02-05', 'rent': 500, 'charges': 50}]
        out = self.metrics([sci('f', 'SCI Loyers')], records, calls)
        self.assertEqual(out['total']['overdue'], 350)


class MoneyRoundingTests(unittest.TestCase):
    """Arrondi commercial : un demi-centime s'éloigne de zéro, comme dans Excel."""

    def test_half_cent_rounds_away_from_zero(self):
        self.assertEqual(app.round_half_up(1.005), 1.01)
        self.assertEqual(app.round_half_up(2.675), 2.68)
        self.assertEqual(app.round_half_up(-1.005), -1.01)
        self.assertEqual(app.round_half_up(-2.675), -2.68)
        self.assertEqual(app.round_half_up(0.125), 0.13)

    def test_record_amounts_use_commercial_rounding(self):
        cleaned = app.clean('entries', {'label': 'Loyer', 'date': '2026-01-05',
                                        'direction': 'Recette', 'amount': 2.675})
        self.assertEqual(cleaned['amount'], 2.68)
        self.assertEqual(app.clean('sci', {'name': 'T', 'cca': -1.005})['cca'], -1.01)
        self.assertEqual(app.clean('calls', {'lease_id': 'bail-1', 'period': '2026-02',
                                             'due': '2026-02-05', 'rent': 1.005})['rent'], 1.01)

    @unittest.skipUnless(shutil.which('node'), 'Node.js est nécessaire pour les calculs de l’interface')
    def test_interface_rounding_matches_excel(self):
        source = """
%s
const values=[1.005,2.675,-1.005,-2.675,0.125,1.004];
console.log(JSON.stringify(values.map(v=>r2(v))));
""" % calculation_block()
        with tempfile.NamedTemporaryFile('w', suffix='.js', delete=False, encoding='utf-8') as f:
            f.write(source)
            path = f.name
        try:
            result = subprocess.run(['node', path], capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), [1.01, 2.68, -1.01, -2.68, 0.13, 1.0])
        finally:
            Path(path).unlink(missing_ok=True)


class DateStorageTests(unittest.TestCase):
    def test_dates_are_written_in_iso_format(self):
        clean = app.clean
        self.assertEqual(clean('entries', {'label': 'Loyer', 'date': '2026-01-05',
                                           'direction': 'Recette', 'amount': 10})['date'],
                         '2026-01-05')
        self.assertEqual(clean('calls', {'lease_id': 'bail-1', 'period': '2026-02',
                                         'due': '2026-02-05', 'rent': 1})['due'],
                         '2026-02-05')


if __name__ == '__main__':
    unittest.main()
