import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { createServer, searchForWorkspaceRoot } from 'vite';

const panel = fileURLToPath(new URL('../', import.meta.url));
const root = searchForWorkspaceRoot(panel);
const args = process.argv.slice(2).filter(arg => arg !== '--');
const fullDesktop = args.includes('--desktop');
const server = await createServer({ root: panel, server: { host: '127.0.0.1' } });
try {
  await server.listen();
  const url = server.resolvedUrls.local[0];
  console.log(`BoxAgent renderer · ${url}`);
  const launch = fullDesktop
    ? process.platform === 'win32'
      ? ['powershell.exe', '-NoProfile', '-File', 'scripts/run-pet.ps1']
      : ['sh', 'scripts/run-local.sh']
    : [process.execPath, 'web/panel/scripts/launch.cjs'];
  const [command, ...launchArgs] = launch;
  const child = spawn(command, [...launchArgs, ...args.filter(arg => arg !== '--desktop')], {
    cwd: root, stdio: 'inherit', env: { ...process.env, VITE_DEV_SERVER_URL: url },
  });
  const stop = () => child.kill('SIGINT');
  process.on('SIGINT', stop);
  process.on('SIGTERM', stop);
  try {
    process.exitCode = await new Promise((resolve, reject) => {
      child.once('error', reject);
      child.once('exit', (code, signal) => resolve(code ?? (signal ? 1 : 0)));
    });
  } finally {
    process.off('SIGINT', stop);
    process.off('SIGTERM', stop);
  }
} finally {
  await server.close();
}
