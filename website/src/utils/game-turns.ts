import type { Snapshot } from '../types/game-export';

const STEP_LABELS: Record<string, string> = {
  PRECOMBAT_MAIN: 'Precombat Main',
  POSTCOMBAT_MAIN: 'Postcombat Main',
  BEGIN_COMBAT: 'Beginning of Combat',
  DECLARE_ATTACKERS: 'Declare Attackers',
  DECLARE_BLOCKERS: 'Declare Blockers',
  COMBAT_DAMAGE: 'Combat Damage',
  FIRST_COMBAT_DAMAGE: 'Combat Damage',
  END_COMBAT: 'End Combat',
  END_TURN: 'End Step',
  CLEANUP: 'Cleanup',
  UPKEEP: 'Upkeep',
  DRAW: 'Draw Step',
  UNTAP: 'Untap',
};

export function formatPhaseStep(phase: string | null | undefined, step: string | null | undefined): string {
  const key = step || phase || '';
  if (STEP_LABELS[key]) return STEP_LABELS[key];
  if (!key) return '';
  return key.toLowerCase().replace(/_/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase());
}

export function formatTurnLabel(playerTurn: number | null, activePlayer: string | null | undefined): string {
  if (!activePlayer && playerTurn == null) return 'Pregame';
  const turnNum = playerTurn != null ? 'Turn ' + playerTurn : 'Turn ?';
  if (activePlayer) return activePlayer + "'s " + turnNum;
  return turnNum;
}

// Older logs use the same round number for several players. Extra turns
// can also change the turn number without changing the active player.
export function replayTurns(snapshots: Snapshot[]) {
  const counts = new Map<string, number>();
  const starts: number[] = [];
  const numbers: (number | null)[] = [];
  const transitions: { index: number; kind: 'turn-sep' | 'phase-sep'; label: string }[] = [];
  let lastActive: Snapshot | undefined;
  for (const [index, snap] of snapshots.entries()) {
    const prev = snapshots[index - 1];
    const player = snap.active_player;
    const newTurn = !prev || snap.turn !== prev.turn || player !== prev.active_player;
    if (newTurn) starts.push(index);

    let number: number | null = null;
    if (player) {
      if (player !== lastActive?.active_player || snap.turn !== lastActive.turn) {
        counts.set(player, (counts.get(player) ?? 0) + 1);
      }
      number = counts.get(player)!;
      lastActive = snap;
    }
    numbers.push(number);
    if (!prev) continue;
    if (newTurn) {
      transitions.push({ index, kind: 'turn-sep', label: formatTurnLabel(number, player) });
    } else if (snap.phase !== prev.phase || snap.step !== prev.step) {
      transitions.push({ index, kind: 'phase-sep', label: formatPhaseStep(snap.phase, snap.step) });
    }
  }
  return { starts, numbers, transitions };
}

export function phaseBarLabel(snap: Snapshot, playerTurn: number | null) {
  const phase = snap.phase || '';
  const step = snap.step && snap.step !== phase ? ' / ' + snap.step : '';
  return formatTurnLabel(playerTurn, snap.active_player) + ' — ' + phase + step;
}
