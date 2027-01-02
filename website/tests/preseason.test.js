import { EventEmitter } from 'node:events';
import path from 'node:path';
import { afterEach, expect, it, vi } from 'vitest';

import { preseasonDirectory, preseasonReplays } from '../preseason.mjs';

afterEach(() => vi.unstubAllEnvs());

function server() {
  const watcher = new EventEmitter();
  watcher.add = vi.fn();
  const environment = consumer => ({ config: { consumer }, hot: { send: vi.fn() } });
  const environments = { ssr: environment('server'), prerender: environment('server'), client: environment('client') };
  preseasonReplays().configureServer({ watcher, environments });
  return { watcher, environments };
}

it('leaves the private directory unwatched by default', () => {
  vi.stubEnv('MAGEBENCH_PRESEASON', undefined);
  expect(server().watcher.add).not.toHaveBeenCalled();
  vi.stubEnv('MAGEBENCH_PRESEASON', '../other');
  expect(server).toThrow('Expected a local preseason name');
});

it('refreshes cached page and asset paths only for exports from the selected preseason', () => {
  vi.stubEnv('MAGEBENCH_PRESEASON', 'test-round');
  const { watcher, environments } = server();
  const directory = preseasonDirectory('test-round');
  expect(watcher.add).toHaveBeenCalledWith(directory);
  watcher.emit('all', 'add', path.join(preseasonDirectory('other'), 'game_a.json5'));
  watcher.emit('all', 'change', path.join(directory, 'game_a.json5.tmp'));
  watcher.emit('all', 'addDir', path.join(directory, 'games'));
  expect(environments.ssr.hot.send).not.toHaveBeenCalled();
  watcher.emit('all', 'add', path.join(directory, 'game_a.json5'));
  watcher.emit('all', 'change', path.join(directory, 'game_b.json5.gz'));
  watcher.emit('all', 'unlink', path.join(directory, 'game_a.json5'));
  for (const environment of [environments.ssr, environments.prerender]) {
    expect(environment.hot.send).toHaveBeenCalledTimes(3);
    expect(environment.hot.send).toHaveBeenCalledWith('astro:content-changed', {});
  }
  expect(environments.client.hot.send).not.toHaveBeenCalled();
});
