# Poweramp VPN Streamer

極簡單檔 Python HTTP 音樂串流伺服器（僅使用 Python 內建標準庫），讓手機上的 **Poweramp** 透過 VPN（Tailscale / WireGuard / OpenVPN）直接串流播放 NAS 內的無損音樂（FLAC / WAV / MP3 / M4A）。

## 功能特色

- **免驗證 HTTP Range 串流**：支援 `206 Partial Content` / `Accept-Ranges: bytes`，Poweramp 可順暢拖曳進度條。
- **自動生成 `playlist.m3u8`**：遞迴掃描音樂目錄並輸出 UTF-8 編碼與完整 URL Encode 的播放清單。
- **VPN 優先自動偵測**：自動偵測 `tailscale*`（`100.64.0.0/10`）、`wg*`、`tun*`、`zt*` 等 VPN 網卡 IP；若 VPN 架設於路由器則自動退回區網 IP。
- **行動網路連線保護**：支援 `--vpn-only` 僅綁定 VPN 網卡，並啟用 `SO_KEEPALIVE`、`TCP_NODELAY` 與 30 秒逾時回收。

## 啟動指令

```bash
# VPN 裝在 NAS 上（自動偵測 VPN IP）
python3 music_server.py -d /path/to/music -p 8080

# 僅允許 VPN 網卡連線（不對區網/外網開放）
python3 music_server.py -d /path/to/music -p 8080 --vpn-only

# 手動指定 VPN IP 或 MagicDNS
python3 music_server.py -d /path/to/music -p 8080 --ip 100.x.y.z

# 使用環境變數啟動
MUSIC_DIR=/path/to/music PORT=8080 VPN_IP=100.x.y.z VPN_ONLY=1 python3 music_server.py
```

## 參數與環境變數

| 參數 | 環境變數 | 預設值 | 說明 |
| --- | --- | --- | --- |
| `-d, --dir` | `MUSIC_DIR` | `.` | 音樂資料夾路徑 |
| `-p, --port` | `PORT` | `8080` | 伺服器連接埠 |
| `-b, --bind` | `BIND_HOST` | `0.0.0.0` | 監聽位址 |
| `--ip` | `VPN_IP` / `SERVER_IP` | 自動偵測 | 寫入 `.m3u8` 的 VPN IP 或網域 |
| `--scheme` | `SCHEME` | `http` | 播放清單網址協定（`http` / `https`） |
| `--vpn-only` | `VPN_ONLY` | `false` | 僅監聽 VPN 網卡 IP |

## Poweramp 匯入播放清單

1. 手機連上 VPN，以瀏覽器開啟終端機顯示的 `http://<VPN_IP>:8080/playlist.m3u8` 並下載。
2. 開啟 Poweramp → **設定** → **媒體庫** → **音樂資料夾**，勾選存放 `playlist.m3u8` 的資料夾。
3. 進入 **媒體庫** → **播放清單**（若未出現點右上角 **重新掃描**），點擊 `playlist.m3u8` 即可串流播放。
