# mirror_website

https://sekewei.github.io/mirror_website/

網站備份。遞迴撈取指定網站（只抓同網域，外連不跟），依三層結構存放，GitHub Pages 可點選子頁面。

## 結構

- `index.html` — 總索引：備份的網站清單
- `sites/<網域>/` — 一個網站一個資料夾，照原網站路徑放，站內連結改相對路徑
  - `_site.json` — 起始 URL、抓取設定
  - `_manifest.json` — 每頁 URL、檔案路徑、抓取時間、內容雜湊
- `pages/` — 單頁清單備份（散的 URL，一頁一個資料夾）

## 版本

用 git 歷史當版本：repo 裡永遠是最新版。每週六上午（Asia/Taipei）GitHub Actions 自動重抓（`crawl.py --all`，讀 `sites/*/_site.json`），內容有變更才 commit 並重新部署 Pages；沒變更不 commit。

## 已備份網站

<!-- sites:start -->
- lingpu.im.tku.edu.tw — 2026-12-26，27 頁，620,466 bytes。抓 /share/ 與 /course26/（含 ds 課程頁 8 頁、os/ccna/aws 等子目錄）；staticmap 在範圍外未抓，外站連結保留原 href。
<!-- sites:end -->
