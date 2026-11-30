# Copyright (C) 2026 Open Source Robotics Foundation
# SPDX-License-Identifier: Apache-2.0
"""Prevent current reports from becoming an append-only audit log."""
import copy
import base64
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('status_updater', Path(__file__).resolve().parents[1] / 'scripts/update-status.py')
updater = importlib.util.module_from_spec(spec)
spec.loader.exec_module(updater)


class CurrentReportTests(unittest.TestCase):
    def report(self, repository='gz-sim-rs'):
        return dict(schema_version=1, repository=repository,
                    updated_at=datetime.now(timezone.utc).isoformat(), state='idle',
                    summary='Development paused.', model='Coordinator', active=[],
                    accepted_slices=[], remaining=[], blockers=[], plan_status={},
                    quality=dict(note='Local checks passed; release pending.'))

    def test_concise_current_report_is_valid(self):
        report = self.report()
        self.assertEqual(updater.validate(report, 'gz-sim-rs'), report)

    def test_appended_history_is_rejected_without_modifying_input(self):
        report = self.report()
        report['quality']['note'] = 'Old checkpoint. ' * 100
        before = copy.deepcopy(report)
        with self.assertRaisesRegex(ValueError, 'link detailed evidence'):
            updater.validate(report, 'gz-sim-rs')
        self.assertEqual(report, before)

    def test_current_cards_cannot_expand_into_phase_history(self):
        report = self.report()
        report['active'] = [dict(id='SENSOR-01', title='Old phase', detail='Historical work.')] * 4
        with self.assertRaisesRegex(ValueError, 'three concise'):
            updater.validate(report, 'gz-sim-rs')

    def test_other_owners_historical_reports_remain_valid(self):
        report = self.report('sdformat-rs')
        report['quality']['note'] = 'Existing owner evidence. ' * 100
        self.assertEqual(updater.validate(report, 'sdformat-rs'), report)

    def blob(self, report):
        raw = (json.dumps(report) + '\n').encode()
        sha = hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest()
        return dict(sha=sha, size=len(raw), encoding='base64',
                    content=base64.b64encode(raw).decode())

    def test_large_status_reads_exact_blob_before_ordinary_update(self):
        old = self.report()
        old['updated_at'] = '2026-01-01T00:00:00Z'
        old['retained_evidence'] = 'x' * (1024 * 1024)
        blob = self.blob(old)
        contents = dict(blob, encoding='none', content='')
        new = self.report()
        with patch.object(updater, 'api', side_effect=[contents, blob, dict(commit=dict(html_url='updated'))]) as api:
            updater.publish(new, 'gz-sim-rs')
        self.assertEqual(api.call_args_list[1].args,
                         (f"repos/gazebosim-rs/rewrite-progress/git/blobs/{blob['sha']}",))
        endpoint, body = api.call_args_list[2].args
        self.assertEqual(endpoint, 'repos/gazebosim-rs/rewrite-progress/contents/data/gz-sim-rs.json')
        self.assertEqual((body['branch'], body['sha']), ('status', blob['sha']))
        self.assertEqual(json.loads(base64.b64decode(body['content'])), new)

    def test_blob_corruption_refuses_before_any_write(self):
        blob = self.blob(self.report())
        contents = dict(blob, encoding='none', content='')
        for change in (dict(sha='0' * 40), dict(content=base64.b64encode(b'{}').decode()),
                       dict(encoding='none'), dict(content='invalid!')):
            with self.subTest(change=change), patch.object(updater, 'api', return_value=dict(blob, **change)) as api:
                with self.assertRaises(ValueError):
                    updater.previous_report(contents)
                self.assertEqual(len(api.call_args_list), 1)
                self.assertEqual(len(api.call_args.args), 1)

    def test_small_report_needs_no_blob_request_and_newer_large_report_is_preserved(self):
        report = self.report()
        with patch.object(updater, 'api') as api:
            self.assertEqual(updater.previous_report(self.blob(report)), report)
            api.assert_not_called()
        newer = dict(report, updated_at='2999-01-01T00:00:00Z')
        blob = self.blob(newer)
        with patch.object(updater, 'api', side_effect=[dict(blob, encoding='none', content=''), blob]) as api:
            with self.assertRaisesRegex(ValueError, 'newer report'):
                updater.publish(report, 'gz-sim-rs')
            self.assertEqual(len(api.call_args_list), 2)


if __name__ == '__main__':
    unittest.main()
