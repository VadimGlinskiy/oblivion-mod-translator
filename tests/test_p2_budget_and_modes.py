from __future__ import annotations

import argparse
import contextlib
import io
import json
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import eet_tool  # noqa: E402
from tests.test_local_engine import MockLocalServer, make_xml, run_cli  # noqa: E402
from translator.cost import (  # noqa: E402
    BudgetExceededError,
    BudgetLedger,
    resolve_effective_budget,
    upper_bound_call_cost,
)
from translator.pipeline import (  # noqa: E402
    run_cloud_translation,
    should_route_to_cloud,
    validate_cloud_mode_preflight,
)
from translator.providers import ProviderUnavailableError  # noqa: E402


class _FakeCloudClient:
    """In-memory cloud client double (zero network calls) for deterministic P2 tests."""

    def __init__(self, *, fail_timeout: bool = False):
        self.fail_timeout = fail_timeout
        self.structured_output_supported = True
        self.calls: list[dict] = []

    def chat_completion(self, *, model, system_prompt, user_payload, max_tokens, temperature=0.2):
        self.calls.append({'model': model, 'user_payload': user_payload})
        if self.fail_timeout:
            raise ProviderUnavailableError('simulated cloud timeout')
        targets = json.loads(user_payload)['targets']
        return {
            'content': json.dumps({k: f'Облачный перевод {k}' for k in targets}, ensure_ascii=False),
            'finish_reason': 'stop',
            'usage': {
                'input_tokens': 10_000,
                'cached_input_tokens': 4_000,
                'output_tokens': 2_000,
                'reasoning_tokens': 0,
                'billable_extra_reasoning_tokens': 0,
                'reliable': True,
            },
            'latency_ms': 42,
        }


class P2BudgetAndModesTests(unittest.TestCase):
    # T13: Budget 1.00 USD, spent 0.85, new reserve 0.20 -> rejected before call; persisted across restarts
    def test_t13_budget_reservation_blocks_overspend_and_persists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / 'work'
            ledger = BudgetLedger(work)
            ledger.reserve(request_id='r1', profile='cloud', stage='entity', reserve_usd=Decimal('0.90'), limit_usd=Decimal('1.00'))
            ledger.settle('r1', Decimal('0.85'))

            # New ledger instance (simulating process restart) still sees 0.85 spent
            ledger2 = BudgetLedger(work)
            self.assertEqual(ledger2.totals()['spent_usd'], Decimal('0.85'))
            with self.assertRaises(BudgetExceededError):
                ledger2.reserve(request_id='r2', profile='cloud', stage='dialogue', reserve_usd=Decimal('0.20'), limit_usd=Decimal('1.00'))
            # Committed remains 0.85 (rejected reserve was not recorded)
            self.assertEqual(ledger2.totals()['committed_usd'], Decimal('0.85'))

    # T14: Timeout retains reservation until reconciliation; settled call records exact 0.030 USD
    def test_t14_timeout_holds_reservation_and_settled_call_records_exact_cost(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mod_path = root / 'mod.xml'
            mod_path.write_bytes(make_xml([
                {'grup': 'ARMO', 'champ': 'FULL', 'edid': 'A1', 'orig': 'Iron Shield'},
            ]))
            work = root / 'work'
            with contextlib.redirect_stdout(io.StringIO()):
                eet_tool.cmd_prepare(argparse.Namespace(
                    mod_xml=str(mod_path), work=str(work),
                    db=str(root / 'no.sqlite'), tm=str(root / 'no-tm.sqlite'), chunk_words=8000,
                ))
            manifest = json.loads((work / 'manifest.json').read_text(encoding='utf-8'))
            cloud_profile = {
                'base_url': 'https://api.example.com/v1',
                'model': 'gpt-test',
                'api_key_env': 'TEST_KEY',
                'api_key': 'sk-fake',
                'context_tokens': 32768,
                'max_output_tokens': 4096,
                'temperature': 0.2,
                'timeout_seconds': 30,
                'pricing': {
                    'input': Decimal('2'),
                    'cached_input': Decimal('0.5'),
                    'output': Decimal('8'),
                    'reasoning': Decimal('8'),
                    'fee_per_request_usd': Decimal('0'),
                    'date': '2026-12-25',
                },
            }
            settings = eet_tool._estimate_config(None)

            # 1) Timeout -> exits with code 4 AND holds reservation in SQLite without auto-retry!
            fake_timeout = _FakeCloudClient(fail_timeout=True)
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    run_cloud_translation(
                        eet_tool,
                        work_dir=work, mod_path=mod_path, manifest=manifest,
                        cloud_profile=cloud_profile, budget_limit_usd=Decimal('1.00'),
                        settings=settings, db_path=root / 'no.sqlite',
                        client_override=fake_timeout,
                    )
            self.assertEqual(raised.exception.code, 4)
            self.assertEqual(len(fake_timeout.calls), 1)
            totals_after_timeout = BudgetLedger(work).totals()
            self.assertEqual(totals_after_timeout['held_timeout_count'], 1)
            self.assertGreater(totals_after_timeout['held_reserved_usd'], Decimal('0'))

            # 2) Successful call on fresh work settles exact 0.030 USD and writes profile/stage breakdown
            work2 = root / 'work2'
            with contextlib.redirect_stdout(io.StringIO()):
                eet_tool.cmd_prepare(argparse.Namespace(
                    mod_xml=str(mod_path), work=str(work2),
                    db=str(root / 'no.sqlite'), tm=str(root / 'no-tm.sqlite'), chunk_words=8000,
                ))
            manifest2 = json.loads((work2 / 'manifest.json').read_text(encoding='utf-8'))
            fake_ok = _FakeCloudClient(fail_timeout=False)
            with contextlib.redirect_stdout(io.StringIO()):
                run_cloud_translation(
                    eet_tool,
                    work_dir=work2, mod_path=mod_path, manifest=manifest2,
                    cloud_profile=cloud_profile, budget_limit_usd=Decimal('1.00'),
                    settings=settings, db_path=root / 'no.sqlite',
                    client_override=fake_ok,
                )
            totals_ok = BudgetLedger(work2).totals()
            self.assertEqual(totals_ok['spent_usd'], Decimal('0.030'))
            self.assertEqual(totals_ok['held_reserved_usd'], Decimal('0'))
            summary = json.loads((work2 / 'reports' / 'summary.json').read_text(encoding='utf-8'))
            self.assertEqual(summary['usage']['by_profile']['cloud']['cost_usd'], '0.030')
            self.assertEqual(summary['usage']['by_stage']['entity']['cost_usd'], '0.030')

    # P2.4 & P2.5: Joint guard (allow_cloud + profile + api_key + positive budget) and stricter CLI limit
    def test_p24_p25_cloud_preflight_and_hybrid_routing(self) -> None:
        base_cfg = {
            'schema_version': 1,
            'profiles': {
                'local': {'context_tokens': 8192, 'max_output_tokens': 3072},
                'cloud': {
                    'base_url': 'https://api.example.com/v1',
                    'model': 'gpt-4.1-mini',
                    'api_key_env': 'CLOUD_KEY',
                    'context_tokens': 32768,
                    'max_output_tokens': 4096,
                    'pricing': {'input': '1', 'output': '4', 'date': '2026-12-25'},
                },
            },
            'budget': {'allow_cloud': False, 'max_cost_usd': '2.00'},
        }
        # allow_cloud=False -> rejected
        with self.assertRaisesRegex(ValueError, 'allow_cloud=true'):
            validate_cloud_mode_preflight('cloud', base_cfg, None, env={'CLOUD_KEY': 'sk-ok'})

        # allow_cloud=True with max_cost_usd=0 -> rejected
        base_cfg['budget'] = {'allow_cloud': True, 'max_cost_usd': 0}
        with self.assertRaisesRegex(ValueError, 'positive budget'):
            validate_cloud_mode_preflight('cloud', base_cfg, None, env={'CLOUD_KEY': 'sk-ok'})

        # Both config (2.00) and CLI (0.50) set -> stricter 0.50 wins
        base_cfg['budget'] = {'allow_cloud': True, 'max_cost_usd': '2.00'}
        _, limit = validate_cloud_mode_preflight('hybrid', base_cfg, Decimal('0.50'), env={'CLOUD_KEY': 'sk-ok'})
        self.assertEqual(limit, Decimal('0.50'))
        self.assertEqual(resolve_effective_budget(base_cfg['budget'], Decimal('5.00'))[1], Decimal('2.00'))

        # Hybrid routing: books & failed_locally -> cloud; standard entity/dialogue -> local
        self.assertTrue(should_route_to_cloud('hybrid', 'book'))
        self.assertFalse(should_route_to_cloud('hybrid', 'entity'))
        self.assertTrue(should_route_to_cloud('hybrid', 'dialogue', failed_locally=True))
        self.assertFalse(should_route_to_cloud('local', 'book'))

        # CLI rejects --mode cloud when allow_cloud=false BEFORE creating work dir (code 2)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mod = root / 'm.xml'
            mod.write_bytes(make_xml([{'grup': 'ARMO', 'champ': 'FULL', 'orig': 'Helm'}]))
            cfg_path = root / 'cfg.json'
            base_cfg['budget'] = {'allow_cloud': False, 'max_cost_usd': '1.00'}
            cfg_path.write_text(json.dumps(base_cfg), encoding='utf-8')
            work = root / 'never_created'
            res = run_cli(
                'translate', str(mod), '--work', str(work),
                '--mode', 'cloud', '--config', str(cfg_path),
                env_extra={'CLOUD_KEY': 'sk-ok'},
            )
            self.assertEqual(res.returncode, 2, res.stderr)
            self.assertFalse(work.exists())

    # T13 via run_cloud_translation: reserve exceeds limit -> exit code 5 and 0 provider calls!
    def test_t13_cloud_run_exits_5_with_zero_provider_calls_when_budget_too_small(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mod_path = root / 'mod.xml'
            mod_path.write_bytes(make_xml([{'grup': 'ARMO', 'champ': 'FULL', 'edid': 'A1', 'orig': 'Iron Shield'}]))
            work = root / 'work'
            with contextlib.redirect_stdout(io.StringIO()):
                eet_tool.cmd_prepare(argparse.Namespace(
                    mod_xml=str(mod_path), work=str(work),
                    db=str(root / 'no.sqlite'), tm=str(root / 'no-tm.sqlite'), chunk_words=8000,
                ))
            manifest = json.loads((work / 'manifest.json').read_text(encoding='utf-8'))
            # Pre-seed 0.85 spent in ledger; max_output_tokens=4096 at $50/M = $0.2048 reserve > $0.15 remaining
            ledger = BudgetLedger(work)
            ledger.reserve(request_id='prev', profile='cloud', stage='entity', reserve_usd=Decimal('0.85'), limit_usd=Decimal('1.00'))
            ledger.settle('prev', Decimal('0.85'))

            cloud_profile = {
                'base_url': 'https://api.example.com/v1',
                'model': 'gpt-expensive',
                'api_key_env': 'TEST_KEY',
                'api_key': 'sk-fake',
                'context_tokens': 32768,
                'max_output_tokens': 4096,
                'temperature': 0.2,
                'timeout_seconds': 30,
                'pricing': {
                    'input': Decimal('10'),
                    'cached_input': Decimal('10'),
                    'output': Decimal('50'),
                    'reasoning': Decimal('50'),
                    'fee_per_request_usd': Decimal('0'),
                    'date': '2026-12-25',
                },
            }
            fake = _FakeCloudClient()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    run_cloud_translation(
                        eet_tool,
                        work_dir=work, mod_path=mod_path, manifest=manifest,
                        cloud_profile=cloud_profile, budget_limit_usd=Decimal('1.00'),
                        settings=eet_tool._estimate_config(None), db_path=root / 'no.sqlite',
                        client_override=fake,
                    )
            self.assertEqual(raised.exception.code, 5)
            self.assertEqual(len(fake.calls), 0)


if __name__ == '__main__':
    unittest.main()
