import { build } from 'esbuild';
import { copyFile, mkdir, rm } from 'node:fs/promises';

const out = process.argv.includes('--pages') ? 'dist/site' : 'src/agentpass/static';
await rm(out, { recursive: true, force: true });
await mkdir(`${out}/licenses`, { recursive: true });
await copyFile('LICENSE', `${out}/licenses/agentpass.txt`);
await build({ entryPoints: ['web/app.js'], outdir: out, bundle: true, format: 'esm', minify: true });
for (const name of ['index.html', 'app.css', 'icon.svg']) await copyFile(`web/${name}`, `${out}/${name}`);
for (const name of ['marked', 'dompurify']) await copyFile(`node_modules/${name}/LICENSE`, `${out}/licenses/${name}.txt`);
