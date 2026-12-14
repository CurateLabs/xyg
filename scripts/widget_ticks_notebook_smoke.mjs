#!/usr/bin/env node
// #1123: the default comm-backed widget paints Rust/WASM ticks in a real
// JupyterLab or Notebook 7 frontend, with no served tick asset, follows wheel
// zoom, and the kernel serves the inline module once for the whole page.
//
// usage: node scripts/widget_ticks_notebook_smoke.mjs [--frontend jupyterlab|notebook7]
// XYG_WIDGET_JUPYTER overrides the jupyter-lab / jupyter-notebook executable
// (its environment needs ipykernel, anywidget, and numpy); XYG_CHROMIUM picks
// the browser.
import assert from 'node:assert/strict';
import {spawn} from 'node:child_process';
import {cp, mkdir, mkdtemp, writeFile} from 'node:fs/promises';
import {createServer} from 'node:net';
import {join} from 'node:path';
import {fileURLToPath} from 'node:url';
import {chromium} from 'playwright';
import {namedIdleKernel} from './graph_notebook_kernel_witness.mjs';

const args = process.argv.slice(2);
if (args.length !== 0 && (args.length !== 2 || args[0] !== '--frontend' || !['jupyterlab', 'notebook7'].includes(args[1])))
  throw Error('usage: widget_ticks_notebook_smoke.mjs [--frontend jupyterlab|notebook7]');
const kind = args[1] ?? 'jupyterlab';
const root = fileURLToPath(new URL('../', import.meta.url));
await mkdir(join(root, 'target'), {recursive: true});
const temp = await mkdtemp(join(root, 'target/xyg-widget-ticks-'));
await cp(join(root, 'tests/notebook_widget_ticks.ipynb'), join(temp, 'ticks.ipynb'));
for (const name of ['runtime', 'config', 'data']) await mkdir(join(temp, name));
const allocator = createServer();
await new Promise((r) => allocator.listen(0, '127.0.0.1', r));
const port = allocator.address().port;
await new Promise((r) => allocator.close(r));
const origin = `http://127.0.0.1:${port}`;
const route = kind === 'notebook7' ? '/notebooks/ticks.ipynb' : '/lab/tree/ticks.ipynb';
const server = spawn(process.env.XYG_WIDGET_JUPYTER ?? join(root, kind === 'notebook7' ? '.venv/bin/jupyter-notebook' : '.venv/bin/jupyter-lab'), [
  '--no-browser', '--ServerApp.ip=127.0.0.1', `--ServerApp.port=${port}`, `--ServerApp.root_dir=${temp}`,
  '--IdentityProvider.token=', '--ServerApp.password=',
], {cwd: root, env: {...process.env, XYG_NATIVE_LIB: join(root, 'target/release/libxyg_core.so'),
  PYTHONPATH: `${root}/python`, JUPYTER_RUNTIME_DIR: join(temp, 'runtime'),
  JUPYTER_CONFIG_DIR: join(temp, 'config'), JUPYTER_DATA_DIR: join(temp, 'data')}, stdio: ['ignore', 'pipe', 'pipe']});
let logs = '', browser, page, startupError;
const errors = [], external = [], tickAssetRequests = [];
server.on('error', (error) => { startupError = error; });
server.stdout.on('data', (b) => logs += b);
server.stderr.on('data', (b) => logs += b);

const ticks = (index) => page.evaluate((index) => {
  const roots = [...document.querySelectorAll('.jp-OutputArea [data-xy-tick-state]')];
  const root = roots[index];
  return {
    count: roots.length,
    state: root?.dataset.xyTickState ?? null,
    labels: root ? [...root.querySelectorAll('[data-xy-label-kind="tick"]')].map((n) => n.textContent.trim()).filter(Boolean) : [],
  };
}, index);

try {
  for (let i = 0; i < 100; i++) {
    if (startupError) throw startupError;
    try { if ((await fetch(origin + '/api/status')).ok) break; } catch {}
    await new Promise((r) => setTimeout(r, 100));
  }
  browser = await chromium.launch({...(process.env.XYG_CHROMIUM ? {executablePath: process.env.XYG_CHROMIUM} : {}),
    args: ['--use-gl=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist']});
  page = await browser.newPage({viewport: {width: 1200, height: 1100}});
  page.on('pageerror', (e) => errors.push(e.message));
  await page.route('**/*', (r) => {
    const u = new URL(r.request().url());
    if (/wasm-worker\.js$|xyg-wasm\.wasm$|xyg-wasm-inline\.js$/.test(u.pathname)) tickAssetRequests.push(u.href);
    if (!['http:', 'https:'].includes(u.protocol) || u.origin === origin) return r.continue();
    external.push(u.href);
    return r.abort();
  });
  await page.goto(origin + route);
  const app = await page.evaluate(() => JSON.parse(document.getElementById('jupyter-config-data')?.textContent || '{}').appName);
  assert.equal(app, kind === 'notebook7' ? 'Jupyter Notebook' : 'JupyterLab');
  await page.locator('.jp-Notebook .jp-Cell').first().waitFor({timeout: 45000});
  const select = page.getByRole('button', {name: 'Select'});
  if (await select.count()) await select.click();
  await namedIdleKernel(page, kind);
  const cell = async (index) => {
    await page.locator('.jp-Notebook .jp-Cell').nth(index).locator('.cm-content').click();
    await page.keyboard.press('Shift+Enter');
  };
  await cell(0);
  await page.waitForFunction(() => {
    const roots = [...document.querySelectorAll('.jp-OutputArea [data-xy-tick-state]')];
    return roots.length === 2 && roots.every((root) => root.dataset.xyTickState === 'rust-wasm');
  }, null, {timeout: 60000});
  const home = [await ticks(0), await ticks(1)];
  for (const result of home) assert.ok(result.labels.length >= 4, JSON.stringify(result));
  const box = await page.locator('.jp-OutputArea [data-xy-tick-state]').first().boundingBox();
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  for (let i = 0; i < 4; i++) { await page.mouse.wheel(0, -300); await page.waitForTimeout(150); }
  await page.waitForFunction((before) => {
    const root = document.querySelector('.jp-OutputArea [data-xy-tick-state]');
    const now = [...root.querySelectorAll('[data-xy-label-kind="tick"]')].map((n) => n.textContent.trim()).filter(Boolean);
    return root.dataset.xyTickState === 'rust-wasm' && now.length >= 2 && JSON.stringify(now) !== before;
  }, JSON.stringify(home[0].labels), {timeout: 20000});
  const zoomed = await ticks(0);
  await page.screenshot({path: join(temp, 'widget-ticks.png')});
  await cell(1);
  const output = page.locator('.jp-Notebook .jp-Cell').nth(1).locator('.jp-OutputArea');
  await output.getByText('XYG widget ticks report', {exact: false}).waitFor({timeout: 15000});
  const report = JSON.parse((await output.innerText()).split('XYG widget ticks report')[1].trim());
  assert.match(report.digest, /^[0-9a-f]{64}$/);
  assert.deepEqual(report.requests, [report.digest], 'one inline module request serves every widget on the page');
  assert.deepEqual(tickAssetRequests, [], 'no served tick asset is fetched');
  assert.deepEqual(external, []);
  assert.deepEqual(errors, []);
  const result = {ok: true, frontend: kind, home, zoomed, requests: report.requests.length, artifactDir: temp};
  await writeFile(join(temp, 'report.json'), JSON.stringify(result, null, 2) + '\n');
  console.log(JSON.stringify(result));
} catch (error) {
  await writeFile(join(temp, 'failure.json'), JSON.stringify({error: error.stack, logs, errors,
    body: await page?.locator('body').innerText().catch(() => '')}, null, 2));
  throw error;
} finally {
  await browser?.close();
  server.kill('SIGTERM');
}
