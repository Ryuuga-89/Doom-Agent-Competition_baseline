export interface MatchSummary {
  id: string
  status: 'starting' | 'running' | 'stopping' | 'completed' | 'aborted' | 'cleanup_error'
  stop_reason: string | null
  result: {
    reason: string
    outcome: 'win' | 'draw' | 'aborted'
    winner_slot?: 0 | 1 | null
    stats?: { slot: number; participant_id: string; frags: number; deaths: number }[]
    game_tics?: number | null
    cleanup?: { verified?: boolean }
  } | null
  media: { replaced_frames: number; agent_tic_gaps: number } | null
}

export function inPlay(status: MatchSummary['status']) {
  return status === 'starting' || status === 'running'
}

export function formatResult(match: MatchSummary) {
  const result = match.result
  const outcome = result?.outcome === 'win'
    ? (result.winner_slot === 1 ? '勝利（Human）' : result.winner_slot === 0 ? '敗北（AIの勝利）' : '—')
    : result?.outcome === 'draw' ? '引き分け' : result?.outcome === 'aborted' ? '中断' : '—'
  const verified = result?.cleanup?.verified
  const cleanup = match.status === 'cleanup_error' || verified === false ? '失敗'
    : verified === true ? '成功' : '—'
  return [
    `終了理由 ${result?.reason ?? '—'}`,
    `停止理由 ${match.stop_reason ?? '—'}`,
    `勝敗 ${outcome}`,
    ...(result?.stats ?? []).map(score =>
      `${score.slot === 1 ? 'Human' : 'AI'} (${score.participant_id})  frag ${score.frags ?? '—'} / death ${score.deaths ?? '—'}`),
    `game_tics ${result?.game_tics ?? '—'}`,
    `cleanup ${cleanup}`,
  ].join('\n')
}
