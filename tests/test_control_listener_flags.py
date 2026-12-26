"""Service Control listener health only counts protocols that are switched
on: a terminal server with rlogin, PETSCII and FTP off (the defaults) is
'all up', not 'partial', and finger is probed on its configured port."""
import io
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from anetbbs.web import control


def _unit(name):
    return next(u for u in control.KNOWN_UNITS if u['unit'] == name)


class ListenerFlagTests(unittest.TestCase):
    def _enrich(self, cfg, unit, up_ports):
        state = {'ActiveState': 'active', 'SubState': 'running', 'ActiveEnterTimestamp': '',
                 'MainPID': '1', 'LoadState': 'loaded'}
        with mock.patch.object(control, '_unit_state', return_value=state), \
                mock.patch.object(control, '_probe_tcp', side_effect=lambda port: port in up_ports), \
                mock.patch.object(control, '_probe_udp', side_effect=lambda port: port in up_ports):
            return control._enrich_unit(cfg, _unit(unit))

    def test_switched_off_protocols_are_not_counted(self):
        cfg = {'TELNET_ENABLED': True, 'SSH_ENABLED': True, 'TELNET_PORT': 2233, 'SSH_PORT': 2234}
        r = self._enrich(cfg, 'anetbbs', {2233, 2234})
        self.assertEqual([p['name'] for p in r['ports']], ['Telnet', 'SSH'])
        self.assertEqual(r['listener_summary'], 'all_up')

    def test_a_switched_on_protocol_that_is_down_still_shows(self):
        cfg = {'TELNET_ENABLED': True, 'SSH_ENABLED': True, 'FTP_ENABLED': True,
               'TELNET_PORT': 2233, 'SSH_PORT': 2234, 'FTP_PORT': 21}
        r = self._enrich(cfg, 'anetbbs', {2233, 2234})
        self.assertEqual(r['listener_summary'], 'partial')

    def test_web_without_msp_and_systat(self):
        r = self._enrich({'WEB_PORT': 5000, 'MSP_ENABLED': False, 'SYSTAT_ENABLED': False},
                         'anetbbs-web', {5000})
        self.assertEqual([p['name'] for p in r['ports']], ['HTTP'])
        self.assertEqual(r['listener_summary'], 'all_up')

    def test_confirmed_systat_failure_counts_as_a_listener_problem(self):
        r = self._enrich({'WEB_PORT': 5000, 'SYSTAT_ENABLED': True}, 'anetbbs-web', {5000})
        self.assertEqual(r['listener_summary'], 'partial')
        self.assertEqual(control._summarize_services([r])['listener_problems'], 1)

    def test_udp_probe_distinguishes_unreadable_tables_from_closed_port(self):
        with mock.patch('builtins.open', side_effect=PermissionError):
            self.assertIsNone(control._probe_udp_uncached(11))
        with mock.patch('builtins.open', side_effect=lambda *a, **kw: io.StringIO('header\n')):
            self.assertIs(control._probe_udp_uncached(11), False)
        with mock.patch('builtins.open', side_effect=[PermissionError(), io.StringIO(
                'header\n0: 00000000000000000000000000000000:000B\n')]):
            self.assertIs(control._probe_udp_uncached(11), True)

    def test_finger_uses_its_configured_port(self):
        r = self._enrich({'FINGER_LISTEN_PORT': 7979}, 'anetbbs-finger', {7979})
        self.assertEqual(r['ports'][0]['port'], 7979)
        self.assertEqual(r['listener_summary'], 'all_up')

    def test_unavailable_state_does_not_probe_ports_or_report_failures(self):
        state = {'ActiveState': 'unknown', 'SubState': 'control service unreachable',
                 'ActiveEnterTimestamp': '', 'MainPID': '0', 'LoadState': 'unknown'}
        with mock.patch.object(control, '_unit_state', return_value=state), \
                mock.patch.object(control, '_probe_tcp') as tcp, \
                mock.patch.object(control, '_probe_udp') as udp:
            service = control._enrich_unit({'SYSTAT_ENABLED': True}, _unit('anetbbs-web'))
        tcp.assert_not_called()
        udp.assert_not_called()
        self.assertEqual([port['up'] for port in service['ports']], [None, None])
        self.assertEqual(service['listener_summary'], 'na')
        self.assertEqual(control._summarize_services([service]), {
            'running': 0, 'total': 1, 'known': 0,
            'listener_problems': 0, 'listener_known': 0,
        })

    def test_summary_separates_measured_failures_from_unknown_services(self):
        up = self._enrich({}, 'anetbbs-web', {5000})
        problem = self._enrich({}, 'anetbbs-finger', set())
        unknown = {'active': 'unknown', 'is_running': False, 'listener_summary': 'na',
                   'ports': [{'up': None}]}
        self.assertEqual(control._summarize_services([up, problem, unknown]), {
            'running': 2, 'total': 3, 'known': 2,
            'listener_problems': 1, 'listener_known': 2,
        })


if __name__ == '__main__':
    unittest.main()
