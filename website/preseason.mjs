import os from 'node:os';
import path from 'node:path';

/** @param {string} name */
export function preseasonDirectory(name) {
  if (!/^[A-Za-z0-9_-]+$/.test(name)) throw new Error('Expected a local preseason name in development');
  return path.join(os.homedir(), '.mage-bench', 'preseason', name, 'exhibitions');
}

/** @returns {import('vite').Plugin} */
export function preseasonReplays() {
  return {
    name: 'preseason-replays',
    configureServer(server) {
      const name = process.env.MAGEBENCH_PRESEASON;
      if (name === undefined) return;
      const directory = preseasonDirectory(name);
      server.watcher.add(directory);
      server.watcher.on('all', (event, file) => {
        if (!['add', 'change', 'unlink'].includes(event)) return;
        if (path.dirname(file) !== directory || !/\.json5(\.gz)?$/.test(file)) return;
        // Astro caches getStaticPaths for both the game page and compressed
        // replay data. Clear those paths without reloading an open replay.
        for (const environment of Object.values(server.environments)) {
          if (environment.config.consumer === 'server') {
            environment.hot.send('astro:content-changed', {});
          }
        }
      });
    },
  };
}
