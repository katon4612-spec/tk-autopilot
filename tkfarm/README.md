# tk-farm 使用说明

自建指纹环境管理器：一个环境 = 一套固定指纹 + 独立 Cookie + 一条 SOCKS5 代理。

## 一键启动
双击 `start.bat`（装好后桌面会有 **TK Farm** 图标，以后点它就行）。
第一次会自动安装 Python 依赖和浏览器内核，之后直接打开面板 http://127.0.0.1:8765 。
添加环境、打开/关闭窗口、检测、测代理、换代理、改备注都在面板里点。
面板在后台运行，没有黑窗口；要停掉它，点面板右上角的“退出”。

下面是不用面板时的备用方式。

## 第一次使用
1. 双击 `setup.bat`：安装 Python 依赖并下载 Camoufox 内核（需要能访问 GitHub / PyPI）。
2. 打开 `proxies.txt`，一行填一个代理，行尾写国家（US / TW）。
3. 双击 `init.bat`：按代理生成环境，写入 `profiles.csv`（US-001、TW-001 …）。
4. 双击 `check.bat`，输入环境名：自动检测出口 IP、时区、WebRTC、TikTok 能否打开。
5. 双击 `open.bat`，输入环境名：打开窗口，手动登录 TikTok。登录状态会保留。

## 换 IP
用 Excel 或记事本打开 `profiles.csv`，改那一行的 `proxy` 列，保存。
下次打开该环境时会保留原指纹和 Cookie，只按新 IP 重新对齐时区、语言、定位。
尽量换同国家同地区的 IP，换完先跑一次 `check.bat`。

## 加新号
在 `proxies.txt` 追加新代理，再跑一次 `init.bat`，已有的环境不会变。

## 文件
- `profiles.csv`：环境表（name, country, proxy, note）。含代理密码，别外传。
- `profiles/<环境名>/launch.json`：固化的指纹，不要手改、不要删。
- `profiles/<环境名>/data/`：该环境的 Cookie 和浏览器数据。

## 注意
- 同一个环境不要同时开两个窗口。
- 密码里如果有 `@ # / ?` 这类符号，用 `host:port:user:pass` 格式更保险。
