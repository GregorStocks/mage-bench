import { type comparisonData, summarize } from '../utils/head-to-head';

export function initHeadToHead(panel: HTMLDetailsElement) {
  const { names, duels } = JSON.parse(panel.dataset.matchups!) as ReturnType<typeof comparisonData>;
  const first = panel.querySelector<HTMLSelectElement>('#first-seat')!;
  const second = panel.querySelector<HTMLSelectElement>('#second-seat')!;
  const links = panel.querySelector<HTMLElement>('#match-replays')!;
  const count = panel.querySelector<HTMLElement>('#match-count')!;
  let games = duels;

  function choices(select: HTMLSelectElement, keys: string[]) {
    const previous = select.value;
    const unique = [...new Set(keys)];
    const options = unique.map(key => {
      const ambiguous = unique.some(other => other !== key && names[other] === names[key]);
      const label = ambiguous ? `${names[key]} · ${key.slice(-8)}` : names[key];
      return new Option(label, key);
    });
    select.replaceChildren(...options);
    if (unique.includes(previous)) select.value = previous;
  }

  function showMatch() {
    const selected = [first.value, second.value];
    const matches = games.filter(g => g.players.every(p => selected.includes(p.key)));
    const totals = selected.map(key => summarize(matches.flatMap(g => g.players.filter(p => p.key === key))));
    const decided = totals[0].wins + totals[1].wins;
    const metric = (name: string, value: (_s: typeof totals[number]) => string, visible = true) => {
      const row = panel.querySelector<HTMLElement>(`[data-metric="${name}"]`)!;
      row.hidden = !visible;
      row.querySelectorAll('strong').forEach((cell, i) => { cell.textContent = value(totals[i]); });
    };
    metric('Wins', s => String(s.wins));
    metric('Completion', s => `${Math.round(s.completed / s.games * 100)}% (${s.completed}/${s.games})`);
    metric('Mean response', s => s.meanResponseMs === null ? '—' : `${(s.meanResponseMs / 1000).toFixed(2)}s (n=${s.responses})`);
    metric('Avg API cost', s => s.meanCost === null ? '—' : `$${s.meanCost.toFixed(4)} (n=${s.apiGames})`);
    metric('Subscription games', s => String(s.subscriptions), totals.some(s => s.subscriptions > 0));
    count.textContent = `${matches.length} ${matches.length === 1 ? 'game' : 'games'} · ${decided} decided`;
    links.replaceChildren(...matches.slice().reverse().map((match, i) => {
      const link = document.createElement('a');
      link.href = '/games/' + encodeURIComponent(match.id);
      link.textContent = `Replay ${i + 1}`;
      link.title = match.id;
      return link;
    }));
  }

  function showOpponents() {
    const faced = games.filter(g => g.players.some(p => p.key === first.value));
    choices(second, faced.flatMap(g => g.players.map(p => p.key)).filter(key => key !== first.value));
    showMatch();
  }

  first.addEventListener('change', showOpponents);
  second.addEventListener('change', showMatch);
  return (format: string) => {
    games = duels.filter(g => format === 'combined' || g.format === format);
    panel.hidden = !games.length;
    if (!games.length) return;
    choices(first, games.flatMap(g => g.players.map(p => p.key)));
    showOpponents();
  };
}
