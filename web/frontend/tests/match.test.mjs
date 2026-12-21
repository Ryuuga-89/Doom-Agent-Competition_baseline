import assert from 'node:assert/strict'
import test from 'node:test'
import { formatResult, inPlay } from '../src/match.ts'

test('renders official scores, outcome, cleanup, and unavailable values', () => {
  const completed = { status: 'completed', stop_reason: null, result: {
    reason: 'time_limit', outcome: 'win', winner_slot: 0, game_tics: 8400, cleanup: { verified: true },
    stats: [{ slot: 0, participant_id: 'random', frags: 0, deaths: 1 }],
  } }
  assert.match(formatResult(completed), /time_limit.*敗北.*AI \(random\)  frag 0 \/ death 1.*8400.*cleanup 成功/s)
  assert.match(formatResult({ ...completed, result: { ...completed.result, outcome: 'draw' } }), /引き分け/)
  assert.match(formatResult({ status: 'cleanup_error', result: null }), /game_tics —\ncleanup 失敗/)
  assert.match(formatResult({ status: 'aborted', stop_reason: 'operator_stop',
    result: { reason: 'cancelled', outcome: 'aborted' } }), /operator_stop.*勝敗 中断/s)
  assert.equal(inPlay('starting'), true)
  for (const terminal of ['completed', 'aborted', 'cleanup_error', 'stopping']) assert(!inPlay(terminal))
})
