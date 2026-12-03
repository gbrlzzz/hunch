"""Offline stage 5 regressions: real workspaces, fake providers, local bridge."""
import importlib.util
import io
import json
import os
import pathlib
import random
import subprocess
import sys
import tempfile
import tomllib
import unittest
from contextlib import redirect_stdout
from unittest import mock

REPO = pathlib.Path(__file__).resolve().parents[1]
PLUGIN = REPO / 'plugin'
if str(PLUGIN) not in sys.path:
    sys.path.insert(0, str(PLUGIN))
from hunch import cli, core, detector, learning, team, workspace

spec = importlib.util.spec_from_file_location('learning_test_hook', PLUGIN / 'scripts' / 'hook.py')
hook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook)


class LearningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=REPO)
        self.addCleanup(self.tmp.cleanup)
        self.data = pathlib.Path(self.tmp.name)
        env = mock.patch.dict(os.environ, {'HUNCH_DATA': str(self.data), 'CLAUDE_PLUGIN_DATA': ''})
        env.start()
        self.addCleanup(env.stop)
        self.manifests = {
            name: {'name': name, 'prior': .5, 'cost': 'free', 'typical_seconds': 0,
                   'operations': ['harvest', 'expand', 'critique', 'design'], 'access': ['web_search']}
            for name in ('alpha', 'beta')
        }
        for patcher in (mock.patch.object(core, 'providers', return_value=self.manifests),
                        mock.patch.object(team.providers, 'available', return_value=(True, 'fake')),
                        mock.patch.object(team.policy, 'provider_allowed', return_value=True)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.iid = workspace.new('Generic fixture question', 'explore', {})

    def call(self, provider='alpha', op='harvest', claims=(), **fields):
        rnd = workspace.next_round(self.iid)
        workspace.add_round(self.iid, dict(provider=provider, operation=op, round=rnd,
                                          seconds=fields.pop('seconds', 12), usd=.02, **fields))
        return workspace.add_claims(self.iid, list(claims), provider, op, rnd)['added']

    def test_quantity_and_model_agreement_are_not_success(self):
        texts = ['Oranges contain seeds', 'Volcanoes emit ash', 'Satellites orbit planets',
                 'Penguins swim underwater', 'Copper conducts electricity']
        self.call(claims=[{'text': t} for t in texts])
        self.call(provider='beta', claims=[{'text': t} for t in texts])
        self.assertTrue(workspace.claims(self.iid)[0]['also_from'])
        self.assertEqual([r['success'] for r in learning.call_outcomes(self.iid)], [False, False])
        workspace.mark(self.iid, 'c1', status='quote_found')
        self.assertEqual([r['success'] for r in learning.call_outcomes(self.iid)], [True, False])

    def test_each_success_signal_and_refutation_override(self):
        c = self.call(claims=[{'text': 'page loads but quote unchecked'}])[0]
        workspace.mark(self.iid, c['id'], status='url_ok')
        self.assertFalse(learning.call_outcomes(self.iid)[-1]['success'])
        # Independent checks are veracity: success.
        for signal in ('quote_found', 'supported'):
            with self.subTest(signal=signal):
                c = self.call(claims=[{'text': signal, 'source_url': 'https://example.org/' + signal}])[0]
                workspace.mark(self.iid, c['id'], status=signal)
                out = learning.call_outcomes(self.iid)[-1]
                self.assertTrue(out['success'] and out['verified'])
                workspace.mark(self.iid, c['id'], status='refuted')
                self.assertFalse(learning.call_outcomes(self.iid)[-1]['success'])

    def test_persuasion_is_not_success(self):
        # Claude accepting, marking decisive or using an unverified fact is influence, not truth.
        for signal in ('accepted', 'decisive', 'used'):
            with self.subTest(signal=signal):
                c = self.call(claims=[{'text': 'unverified fact ' + signal, 'kind': 'fact'}])[0]
                if signal == 'used':
                    workspace.use(self.iid, [c['id']])
                elif signal == 'decisive':
                    workspace.mark(self.iid, c['id'], decisive=True)
                else:
                    workspace.mark(self.iid, c['id'], status=signal)
                out = learning.call_outcomes(self.iid)[-1]
                self.assertTrue(out['influenced'])
                self.assertFalse(out['success'])
                self.assertFalse(out['verified'])
        # A used fact becomes useful once a source check backs it.
        c = self.call(claims=[{'text': 'used then checked', 'source_url': 'https://example.org/x'}])[0]
        workspace.use(self.iid, [c['id']])
        workspace.mark(self.iid, c['id'], status='quote_found')
        out = learning.call_outcomes(self.iid)[-1]
        self.assertTrue(out['success'] and out['useful'])

    def test_used_angle_is_useful_and_used_then_refuted_misleads(self):
        c = self.call(op='critique', claims=[{'text': 'Check the cold-start case', 'kind': 'objection'}])[0]
        workspace.use(self.iid, [c['id']])
        self.assertTrue(learning.call_outcomes(self.iid)[-1]['success'])
        good = self.call(claims=[{'text': 'true one', 'source_url': 'https://example.org/a'},
                                 {'text': 'false but persuasive', 'source_url': 'https://example.org/b'}])
        workspace.mark(self.iid, good[0]['id'], status='quote_found')
        workspace.use(self.iid, [good[1]['id']])
        workspace.mark(self.iid, good[1]['id'], status='refuted')
        out = learning.call_outcomes(self.iid)[-1]
        self.assertTrue(out['misled'])
        self.assertFalse(out['success'])

    def test_supported_needs_a_source(self):
        c = self.call(claims=[{'text': 'no source here'}])[0]
        with self.assertRaises(SystemExit):
            workspace.mark(self.iid, c['id'], status='supported')

    def test_angle_operations_followed_direction_or_objection(self):
        for op, field in [('expand', 'directions'), ('critique', 'objections'), ('design', 'directions')]:
            with self.subTest(op=op):
                self.call(op=op, **{field: [f'Test {op} uncertainty']})
                index = len(workspace.rounds(self.iid)) - 1
                self.assertFalse(learning.call_outcomes(self.iid)[index]['success'])
                self.call(focus=f'Investigate Test {op} uncertainty carefully')
                self.assertTrue(learning.call_outcomes(self.iid)[index]['success'])

    def test_refuted_angle_claim_is_not_success_when_followed(self):
        c = self.call(op='expand', claims=[{'text': 'Measure cache misses'}])[0]
        workspace.mark(self.iid, c['id'], status='refuted')
        self.call(focus='Follow c1: Measure cache misses')
        self.assertFalse(learning.call_outcomes(self.iid)[0]['success'])

    def test_small_sample_interval_and_no_proposal(self):
        self.call()
        result = learning.learn()
        pair = result['stats']['by_pair']['alpha:harvest']
        self.assertEqual((pair['alpha'], pair['beta']), (2, 3))
        lo, hi = pair['interval_80']
        self.assertGreater(hi - lo, .45)
        self.assertEqual(result['proposals'], [])
        self.assertEqual(learning.learn()['stats']['by_pair'], result['stats']['by_pair'])

    def test_strong_evidence_proposal_and_valid_config(self):
        for _ in range(12):
            self.call()
        result = learning.learn()
        self.assertEqual(result['stats']['calls'], 12)
        proposal, = result['proposals']
        self.assertEqual(proposal['evidence']['n'], 12)
        self.assertLess(proposal['evidence']['interval_80'][1], .25)
        parsed = tomllib.loads(proposal['snippet'])
        self.assertEqual(parsed['team']['never_by_operation']['harvest'], ['alpha'])
        self.assertFalse((self.data / 'config.toml').exists())

    def test_source_reliability_calibration_and_no_text_in_stats(self):
        rows = self.call(claims=[
            {'text': 'Secret fixture mango', 'source_url': 'https://example.org/a', 'confidence': 'high'},
            {'text': 'Unrelated willow branch', 'source_url': 'https://example.net/b', 'confidence': 'low'}])
        workspace.mark(self.iid, rows[0]['id'], status='quote_found')
        workspace.mark(self.iid, rows[1]['id'], status='quote_missing')
        pair = learning.learn()['stats']['by_pair']['alpha:harvest']
        self.assertEqual(pair['source_reliability']['verified'], 1)
        self.assertEqual(pair['source_reliability']['sourced'], 2)
        self.assertAlmostEqual(pair['calibration_brier'], .1)
        self.assertNotIn('Secret fixture', learning.stats_path().read_text())

    def test_seeded_thompson_uses_posterior(self):
        for _ in range(12):
            self.call()
        learning.learn()
        def sequence(seed):
            rng = random.Random(seed)
            return [team.choose('harvest', rng=rng)[0][0] for _ in range(30)]
        self.assertEqual(sequence(19), sequence(19))
        self.assertNotEqual(sequence(19), sequence(20))
        rng = mock.Mock(wraps=random.Random(19))
        team.choose('harvest', rng=rng)
        self.assertIn(mock.call(2, 14), rng.betavariate.call_args_list)

    def test_diversity_is_within_investigation(self):
        self.call()
        base = {name: score for score, name, _ in team.candidates('harvest')}
        local = {name: score for score, name, _ in team.candidates('harvest', iid=self.iid)}
        self.assertAlmostEqual(base['alpha'] - local['alpha'], .15)
        self.assertEqual(base['beta'], local['beta'])
        other = workspace.new('Another investigation', 'explore', {})
        self.assertEqual(team.candidates('harvest', iid=other), team.candidates('harvest'))
        self.assertEqual(team.choose('harvest', iid=self.iid, explore=False)[0][0], 'beta')

    def test_latency_fallback_cap_and_observed_latency(self):
        self.manifests['alpha']['typical_seconds'] = 120
        scores = {name: score for score, name, _ in team.candidates('harvest')}
        self.assertAlmostEqual(scores['beta'] - scores['alpha'], .1)
        self.manifests['alpha']['typical_seconds'] = 900
        self.assertAlmostEqual(dict((n, s) for s, n, _ in team.candidates('harvest'))['alpha'], .3)
        self.call(seconds=60)
        learning.learn()
        self.assertAlmostEqual(dict((n, s) for s, n, _ in team.candidates('harvest'))['alpha'], .4 - .05)

    def test_prefer_and_never_remain_hard_rules(self):
        (self.data / 'config.toml').write_text('[team]\nprefer = ["alpha"]\n')
        for explore in (False, True):
            self.assertEqual(team.choose('harvest', used={'alpha': 100}, explore=explore,
                                         rng=random.Random(1))[0][0], 'alpha')
        (self.data / 'config.toml').write_text('[team]\nprefer = ["alpha"]\nnever = ["alpha"]\n')
        self.assertEqual(team.choose('harvest')[0][0], 'beta')

    def test_report_small_samples(self):
        for _ in range(7):
            self.call()
        buf = io.StringIO()
        with redirect_stdout(buf):
            cli.main(['report', '--days', '7'])
        text = buf.getvalue()
        row = next(line for line in text.splitlines() if 'alpha×harvest' in line)
        self.assertIn('insufficient data', row)
        self.assertIn('n=7', row)

    def test_claim_use_cli(self):
        rows = self.call(claims=[{'text': 'Apples grow on trees'}, {'text': 'Rivers flow downhill'}])
        with redirect_stdout(io.StringIO()):
            cli.main(['claim', 'use', *[r['id'] for r in rows], '--inv', self.iid])
        self.assertTrue(all(r['used'] for r in workspace.claims(self.iid)))
        out = learning.call_outcomes(self.iid)[0]
        self.assertTrue(out['influenced'])
        self.assertFalse(out['success'])  # used but unverified: influence only

    def test_bridge_json_stdin_argv_and_idempotence(self):
        script = self.data / 'bridge stub.py'
        output = self.data / 'received.jsonl'
        literal = 'literal;$(never_execute)'
        script.write_text('import json, pathlib, sys\n'
                          'record = {"proposal": json.load(sys.stdin), "arg": sys.argv[2]}\n'
                          'with pathlib.Path(sys.argv[1]).open("a") as f:\n'
                          '    f.write(json.dumps(record) + "\\n")\n')
        argv = [sys.executable, str(script), str(output), literal]
        (self.data / 'config.toml').write_text('[bridges.knowledge_base]\nenabled = true\ncommand = ' + json.dumps(argv) + '\n')
        proposal = {'id': 'never:alpha:harvest', 'summary': 'Generic test', 'snippet': '[team]'}
        with mock.patch.object(learning.subprocess, 'run', wraps=subprocess.run) as run:
            result = learning.export_proposals([proposal])
            self.assertEqual(result['exported'], [proposal['id']])
            self.assertEqual(run.call_args.args[0], argv)
            self.assertIs(run.call_args.kwargs['shell'], False)
            self.assertEqual(json.loads(run.call_args.kwargs['input'])['id'], proposal['id'])
            again = learning.export_proposals([{'id': proposal['id']}])
            self.assertEqual(again['exported'], [])
            self.assertEqual(run.call_count, 1)
        received, = core.jsonl_read(output)
        self.assertEqual(received['arg'], literal)
        self.assertIn(proposal['id'], core.state('exported_proposals'))

    def test_bridge_disabled_by_default(self):
        with mock.patch.object(learning.subprocess, 'run') as run:
            self.assertFalse(learning.export_proposals([{'id': 'test'}])['enabled'])
            run.assert_not_called()

    def test_arms_stable_and_opt_in(self):
        self.assertFalse(core.config()['experiment']['alternate'])
        sessions = [f'session-{i}' for i in range(20)]
        self.assertEqual({learning.assign_arm(s) for s in sessions}, {'full', 'minimal'})
        for session in sessions:
            self.assertIsNone(learning.active_arm(session, {}))
            self.assertIsNone(learning.active_arm(session, {'experiment': {'alternate': False}}))
            self.assertEqual(learning.active_arm(session, {'experiment': {'alternate': True}}), learning.assign_arm(session))

    def invoke_hook(self, payload):
        buf = io.StringIO()
        with mock.patch.object(sys, 'stdin', io.StringIO(json.dumps(payload))), redirect_stdout(buf):
            hook.main()
        return buf.getvalue()

    def test_minimal_text_no_team_and_no_stop_block(self):
        (self.data / 'config.toml').write_text('[experiment]\nalternate = true\n')
        for arm in ('full', 'minimal'):
            session = next(f's{i}' for i in range(50) if learning.assign_arm(f's{i}') == arm)
            out = self.invoke_hook({'hook_event_name': 'UserPromptSubmit', 'session_id': session,
                                    'prompt': 'Research opportunities in developer tools nowadays'})
            context = json.loads(out)['hookSpecificOutput']['additionalContext']
            self.assertEqual('hunch explore' in context, arm == 'full')
            if arm == 'minimal':
                self.assertNotIn('other models', context)
                self.assertNotIn('team', context)
                self.assertNotIn('`hunch`', context)
            out = self.invoke_hook({'hook_event_name': 'Stop', 'session_id': session,
                                    'last_assistant_message': 'I recommend migrating the production database; it costs $400/month.'})
            self.assertEqual(bool(out), arm == 'full')
            event = core.jsonl_read(self.data / 'events.jsonl')[-1]
            self.assertEqual(event['arm'], arm)
            self.assertEqual(event['fired'], arm == 'full')
        self.assertIn('insufficient data', learning.report())

    def test_public_replay_metrics_and_cli(self):
        result = learning.replay()
        self.assertEqual(result['cases'], 20)
        for name in ('freshness', 'judgment'):
            metrics = result[name]
            self.assertGreater(metrics['tp'], 0)
            self.assertGreater(metrics['tn'], 0)
            self.assertEqual(metrics['n'], sum(metrics[k] for k in ('tp', 'fp', 'fn', 'tn')))
            self.assertEqual(metrics['mismatches'], [])
            self.assertEqual((metrics['precision'], metrics['recall']), (1, 1))
        buf = io.StringIO()
        with redirect_stdout(buf):
            cli.main(['replay'])
        self.assertIn('mismatches: 0', buf.getvalue())

    def test_long_unpunctuated_brief_does_not_recurse(self):
        prompt = ' '.join(['edit this file with care and preserve existing behavior'] * 12)
        self.assertFalse(detector.should_fire(prompt)[0])


if __name__ == '__main__':
    unittest.main()
