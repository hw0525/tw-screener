# 台股領先指標篩選器

月營收、籌碼、均線量能、KD、RSI、MACD 條件篩選，含每日族群強弱與左右側兩階段模式。
資料來源：臺灣證券交易所、公開資訊觀測站。每個交易日晚上自動更新。

本工具僅做條件篩選，不構成投資建議。

## 檔案說明

| 檔案 | 用途 |
|---|---|
| `docs/index.html` | 篩選器網頁 |
| `fetch_tw_data.py` | 抓取證交所資料，產生 `stock_data.json` |
| `requirements.txt` | Python 套件清單 |
| `.github/workflows/update.yml` | 每個交易日自動抓資料並發布網頁 |

## 在自己電腦試跑

```
pip install -r requirements.txt
python fetch_tw_data.py --check
python fetch_tw_data.py --out docs/stock_data.json
```
再用瀏覽器打開 `docs/index.html`，按「載入資料」選 `docs/stock_data.json`。
（直接雙擊打開時瀏覽器不允許自動讀取檔案；放上 GitHub Pages 後就會自動載入。）
