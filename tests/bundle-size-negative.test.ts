/**
 * tests/bundle-size-negative.test.ts
 * Gate N4: Negative test proving scripts/check_bundle_size.js fails when
 * a heavy package leaks into modulepreload or Entry JS exceeds budget.
 */

import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { describe, expect, it } from 'vitest';
import { checkBundleSize } from '../scripts/check_bundle_size.js';

describe('Gate N4 Bundle Size & Modulepreload Guard', () => {
  it('fails closed when a heavy package (plotly) is injected into index.html modulepreload', () => {
    const tmpDist = fs.mkdtempSync(path.join(os.tmpdir(), 'etap-n4-neg-'));
    try {
      const assetsDir = path.join(tmpDist, 'assets');
      fs.mkdirSync(assetsDir, { recursive: true });
      fs.writeFileSync(path.join(assetsDir, 'index-abc123.js'), 'console.log("ok");');
      fs.writeFileSync(path.join(assetsDir, 'index-abc123.css'), 'body{margin:0}');
      fs.writeFileSync(
        path.join(tmpDist, 'index.html'),
        '<html><head><link rel="modulepreload" href="/assets/plotly-heavy-chunk.js"></head></html>',
      );

      expect(() => checkBundleSize(tmpDist)).toThrow(/Heavy package 'plotly' leaked into modulepreload/);
    } finally {
      fs.rmSync(tmpDist, { recursive: true, force: true });
    }
  });
});
