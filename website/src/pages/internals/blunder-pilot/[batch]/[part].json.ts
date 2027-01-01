import type { APIContext } from 'astro';
import { pilot, pilotCase } from '../../../../utils/blunder-pilot';
import { loadFullGame, loadGameArchive } from '../../../../utils/load-games';

export function getStaticPaths() {
  const games = new Map(loadGameArchive().map(game => [game.id, game]));
  return pilot.flatMap(({ game_id, cases }, index) => {
    const entry = games.get(game_id);
    if (!entry) throw new Error(`Missing pilot game ${game_id}`);
    const game = loadFullGame(entry);
    const batch = String(index + 1);
    const rows = cases.map((sample, i) => pilotCase(game, sample, i + 1));
    const route = (part: string, data: unknown) => ({ params: { batch, part }, props: { data } });
    return [
      ...rows.map(({ position }) => route(String(position.case), position)),
      route('critiques', rows.flatMap(({ critique }) => critique ? [critique] : [])),
    ];
  });
}

export function GET({ props }: APIContext<{ data: unknown }>) {
  return Response.json(props.data);
}
