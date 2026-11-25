/**
 * scripts/check_bundle_size.js
 * Verifies production UI bundle size budgets (total gzip, Entry JS, Global CSS)
 * and checks dist/index.html modulepreload links for heavy-package leakage.
 *
 * Documented Budgets (Gate N4):
 * - Total JS+CSS Gzip Budget: <= 5.0 MB
 * - Entry JS Gzip Budget:     <= 0.50 MB (512 KB)
 * - Global CSS Gzip Budget:   <= 0.15 MB (153.6 KB)
 * - Disallowed heavy packages in modulepreload: plotly, three, cytoscape, monaco-editor, echarts, xlsx
 *
 * Does NOT implicitly trigger build; fails closed if build artifacts are missing.
 */

import fs from 'node:fs';
import path from 'node:path';
import zlib from 'node:zlib';
import { fileURLToPath } from 'node:url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

const ROOT_DIR = path.resolve(__dirname, '..');
const DEFAULT_UI_DIST_DIR = path.join(ROOT_DIR, 'ui', 'dist');

export const MAX_BUNDLE_SIZE_MB = 5.0;
export const MAX_ENTRY_JS_GZIP_KB = 512.0;
export const MAX_GLOBAL_CSS_GZIP_KB = 153.6;
export const HEAVY_PRELOAD_PACKAGES = [
  'plotly',
  'three',
  'cytoscape',
  'monaco-editor',
  'echarts',
  'xlsx',
];

export function checkBundleSize(uiDistDir = DEFAULT_UI_DIST_DIR) {
  const assetsDir = path.join(uiDistDir, 'assets');
  const indexHtmlPath = path.join(uiDistDir, 'index.html');

  if (!fs.existsSync(assetsDir)) {
    throw new Error('Error: UI dist/assets does not exist. A prior build step (build-ui) is required.');
  }

  const files = fs.readdirSync(assetsDir);
  let totalRawBytes = 0;
  let totalGzipBytes = 0;
  const assetItems = [];

  for (const file of files) {
    if (file.endsWith('.js') || file.endsWith('.css')) {
      const filePath = path.join(assetsDir, file);
      const content = fs.readFileSync(filePath);
      const rawSize = content.length;
      const gzipSize = zlib.gzipSync(content).length;

      totalRawBytes += rawSize;
      totalGzipBytes += gzipSize;

      assetItems.push({
        file,
        type: file.endsWith('.js') ? 'JS' : 'CSS',
        rawKB: Number((rawSize / 1024).toFixed(2)),
        gzipKB: Number((gzipSize / 1024).toFixed(2)),
        gzipBytes: gzipSize,
      });
    }
  }

  if (assetItems.length === 0) {
    throw new Error('Error: No JS or CSS assets found in dist/assets.');
  }

  const totalRawMB = (totalRawBytes / (1024 * 1024)).toFixed(2);
  const totalGzipMB = (totalGzipBytes / (1024 * 1024)).toFixed(2);

  // Entry JS & Global CSS budget checks
  const entryJs = assetItems.find((a) => a.type === 'JS' && /^index-.*\.js$/i.test(a.file))
    || assetItems.filter((a) => a.type === 'JS').sort((a, b) => b.gzipBytes - a.gzipBytes)[0];
  const globalCss = assetItems.find((a) => a.type === 'CSS' && /^index-.*\.css$/i.test(a.file))
    || assetItems.filter((a) => a.type === 'CSS').sort((a, b) => b.gzipBytes - a.gzipBytes)[0];

  console.log('\n========================================');
  console.log('Production UI Bundle Size Summary (Gate N4)');
  console.log('========================================');
  console.log(`Assets scanned:       ${assetItems.length} files (JS & CSS)`);
  console.log(`Total Raw Size:       ${totalRawMB} MB`);
  console.log(`Total Gzip Size:      ${totalGzipMB} MB (budget <= ${MAX_BUNDLE_SIZE_MB} MB)`);
  if (entryJs) {
    console.log(`Entry JS (${entryJs.file}): ${entryJs.gzipKB} KB gzip (budget <= ${MAX_ENTRY_JS_GZIP_KB} KB)`);
  }
  if (globalCss) {
    console.log(`Global CSS (${globalCss.file}): ${globalCss.gzipKB} KB gzip (budget <= ${MAX_GLOBAL_CSS_GZIP_KB} KB)`);
  }
  console.log('========================================\n');

  if (totalGzipBytes > MAX_BUNDLE_SIZE_MB * 1024 * 1024) {
    throw new Error(`BLOCKED: Gzip bundle size ${totalGzipMB} MB exceeds threshold of ${MAX_BUNDLE_SIZE_MB} MB.`);
  }
  if (entryJs && entryJs.gzipKB > MAX_ENTRY_JS_GZIP_KB) {
    throw new Error(`BLOCKED: Entry JS ${entryJs.file} (${entryJs.gzipKB} KB) exceeds ${MAX_ENTRY_JS_GZIP_KB} KB budget.`);
  }
  if (globalCss && globalCss.gzipKB > MAX_GLOBAL_CSS_GZIP_KB) {
    throw new Error(`BLOCKED: Global CSS ${globalCss.file} (${globalCss.gzipKB} KB) exceeds ${MAX_GLOBAL_CSS_GZIP_KB} KB budget.`);
  }

  // Check dist/index.html modulepreload links for heavy-package leakage
  if (fs.existsSync(indexHtmlPath)) {
    const html = fs.readFileSync(indexHtmlPath, 'utf-8');
    const preloadMatches = [...html.matchAll(/<link[^>]+rel=["']modulepreload["'][^>]+href=["']([^"']+)["'][^>]*>/gi)];
    for (const match of preloadMatches) {
      const href = match[1].toLowerCase();
      for (const pkg of HEAVY_PRELOAD_PACKAGES) {
        if (href.includes(pkg)) {
          throw new Error(`BLOCKED: Heavy package '${pkg}' leaked into modulepreload (${match[1]}).`);
        }
      }
    }
  }

  console.log(`Bundle size & modulepreload verification PASSED: ${totalGzipMB} MB <= ${MAX_BUNDLE_SIZE_MB} MB\n`);
  return { totalGzipMB: Number(totalGzipMB), entryJs, globalCss };
}

if (process.argv[1] && path.resolve(process.argv[1]) === __filename) {
  try {
    checkBundleSize();
  } catch (err) {
    console.error(err.message);
    process.exit(1);
  }
}
