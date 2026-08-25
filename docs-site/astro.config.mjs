// @ts-check
import { defineConfig } from 'astro/config';
import starlight from '@astrojs/starlight';

// https://astro.build/config
export default defineConfig({
	site: 'https://ericyuan2007.github.io',
	base: '/GPUPlane/',
	integrations: [
		starlight({
			title: 'GPUPlane',
			description: '个人及小规模 GPU 环境的 Agent-native Training Control Plane',
			defaultLocale: 'root',
			locales: {
				root: { label: '简体中文', lang: 'zh-CN' },
			},
			social: [
				{ icon: 'github', label: 'GitHub', href: 'https://github.com/EricYuan2007/GPUPlane' },
			],
			favicon: '/favicon.svg',
			customCss: ['./src/styles/custom.css'],
			lastUpdated: true,
			sidebar: [
				{ label: '首页', link: '/' },
				{ label: '快速开始', link: '/quickstart/' },
				{ label: '指南', items: [{ autogenerate: { directory: 'guides' } }] },
				{ label: 'MCP 参考', items: [{ autogenerate: { directory: 'mcp' } }] },
				{ label: '参考', items: [{ autogenerate: { directory: 'reference' } }] },
				{ label: '设计文档', items: [{ autogenerate: { directory: 'archive' } }] },
			],
		}),
	],
});
