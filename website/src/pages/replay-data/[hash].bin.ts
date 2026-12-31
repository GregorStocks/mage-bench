import type { APIContext } from 'astro';
import { goldenSlugs, loadGoldenExport } from '../../utils/golden-exports';
import { loadGameArchive } from '../../utils/load-games';
import { replayAsset, type ReplayAsset } from '../../utils/replay-data';

// Keep gzip bytes opaque to the web server. The viewer decompresses them once.
export function getStaticPaths() {
  const assets = new Map<string, ReplayAsset>();
  for (const { asset } of loadGameArchive()) {
    if (asset) assets.set(asset.hash, asset);
  }
  for (const slug of goldenSlugs()) {
    const game = loadGoldenExport(slug);
    if (!game.players.some(p => p.type === 'external')) continue;
    const asset = replayAsset(game);
    if (asset) assets.set(asset.hash, asset);
  }
  return Array.from(assets, ([hash, asset]) => ({ params: { hash }, props: { asset } }));
}

export function GET({ props }: APIContext<{ asset: ReplayAsset }>) {
  return new Response(props.asset.bytes, { headers: { 'Content-Type': 'application/octet-stream' } });
}
