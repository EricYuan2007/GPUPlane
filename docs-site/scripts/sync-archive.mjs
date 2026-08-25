// 构建时把 docs/ 的设计文档镜像为 Starlight 的 archive 内容。
// docs/ 是归档的单一真相来源；本脚本只做三件事：
//   1. 注入 frontmatter（title 取首行 H1，sidebar.order 按文件编号）
//   2. 剥掉正文里的首个 H1（Starlight 会用 frontmatter title 渲染页面标题，避免重复）
//   3. 把仓内相对 .md 链接改写为站内路由相对链接（同目录兄弟关系保持不变）
// 用法：node scripts/sync-archive.mjs（package.json 的 prebuild/predev 自动调用）

import { mkdir, readdir, readFile, rm, writeFile } from 'node:fs/promises';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const SRC = join(root, '..', 'docs');
const OUT = join(root, 'src', 'content', 'docs', 'archive');

const ORDER = { 'README.md': 0 };

function orderOf(file) {
	if (file in ORDER) return ORDER[file];
	const m = /^(\d+)-/.exec(file);
	return m ? Number(m[1]) : 99;
}

function titleOf(body) {
	const m = /^#\s+(.+)$/m.exec(body);
	return m ? m[1].trim() : null;
}

function stripFirstH1(body) {
	return body.replace(/^#\s+.+(\r?\n)+/, '');
}

// 将 `](XX-name.md)` / `](README.md)` 这类仓内相对链接改写为站内相对路由。
// isIndex 决定基准：index 页（/archive/）用 `XX-name/`，编号页（/archive/NN-x/）用 `../XX-name/`。
// 注意 Astro 的路由 slug 会去掉文件名中的点（07-v0.2-x.md → /archive/07-v02-x/），这里同步处理。
function rewriteLinks(body, isIndex) {
	return body.replace(/\]\((README\.md|\d\d-[a-z0-9.-]+\.md)(#[^)]*)?\)/g, (_all, file, anchor = '') => {
		const slug = file === 'README.md' ? '' : file.replace(/\.md$/, '').replace(/\./g, '');
		if (isIndex) return `](${slug ? slug + '/' : './'}${anchor})`;
		return `](${slug ? '../' + slug + '/' : '../'}${anchor})`;
	});
}

const files = (await readdir(SRC)).filter((f) => f.endsWith('.md')).sort();
await rm(OUT, { recursive: true, force: true });
await mkdir(OUT, { recursive: true });

for (const file of files) {
	const raw = await readFile(join(SRC, file), 'utf8');
	const isIndex = file === 'README.md';
	const title = titleOf(raw) ?? file;
	const body = rewriteLinks(stripFirstH1(raw), isIndex).trimStart();
	const frontmatter = [
		'---',
		`title: ${JSON.stringify(title)}`,
		'sidebar:',
		`  order: ${orderOf(file)}`,
		'---',
		'',
	].join('\n');
	const outName = isIndex ? 'index.md' : file;
	await writeFile(join(OUT, outName), frontmatter + body);
	console.log(`archive: docs/${file} -> archive/${outName}`);
}
console.log(`synced ${files.length} docs -> ${OUT}`);
