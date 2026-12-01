export declare const MAX_BUNDLE_SIZE_MB: number;
export declare const MAX_ENTRY_JS_GZIP_KB: number;
export declare const MAX_GLOBAL_CSS_GZIP_KB: number;
export declare const HEAVY_PRELOAD_PACKAGES: readonly string[];

export interface BundleAssetItem {
  file: string;
  type: "JS" | "CSS";
  rawKB: number;
  gzipKB: number;
  gzipBytes: number;
}

export interface BundleSizeSummary {
  totalGzipMB: number;
  entryJs?: BundleAssetItem;
  globalCss?: BundleAssetItem;
}

export declare function checkBundleSize(uiDistDir?: string): BundleSizeSummary;
