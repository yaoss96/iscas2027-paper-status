# ISCAS 2027 论文状态页 / Paper Status

公开页面：<https://yaoss96.github.io/iscas2027-paper-status/>

后台每 3 分钟用 1 个连接探测 5 个 ID：若 epapers2 返回反爬验证页，就跳过并等 3 分钟再探测（几乎零负载）；
若站点正常，立即用 20 个并发连接把 `https://epapers2.org/iscas2027/ESR/paper_details.php?paper_id=xxx`
（xxx = 1000…5000）扫完一轮（约 10 分钟）。epapers2 只对已有公开状态（例如 Final Decision）
的论文向匿名访客返回详情页，其余 ID 返回登录提示页；本工具因此只会记录系统本身
已经公开的内容，不登录、不绕过任何访问控制。

页面不自动刷新，打开或刷新页面时加载最新数据，显示公开论文的 Paper ID、标题、Track、决定、Session。

## 拒稿不列出

决定为拒稿的投稿即使页面公开，也不会被写入数据或在页面上显示（只计入
`status.json` 中的 `rejected_skipped` 数量）。如需包含，给 `scanner.py` 加 `--include-rejects`。

## 文件

  scanner.py            扫描脚本（仅标准库；每个 worker 一条 keep-alive HTTPS 连接）
  docs/index.html       状态页（GitHub Pages，从 main 分支 /docs 发布）
  docs/papers.json      公开论文数据；只在公开集合变化时才重写，避免 git 历史膨胀
  docs/status.json      每轮扫描的统计（公开/非公开/错误数量、耗时）
  docs/probe.json       站点当前是否处于验证状态（状态变化时才更新）
  .github/workflows/scan.yml   每 3 分钟探测，站点正常时立即扫描并提交结果（job 内循环约 2.5 小时后
                                自行续期，不依赖 GitHub 定时器的准点性；cron 仅作兜底）

## 调整扫描速率

在仓库 Settings → Secrets and variables → Actions → Variables 中设置：

  SCAN_WORKERS  并发连接数，默认 20（约 6.6 请求/秒，一轮 1000–5000 约 10 分钟）
  SCAN_DELAY    每个 worker 两次请求之间的间隔秒数，默认 3.0；探测间隔由 PROBE_INTERVAL_SEC（默认 180）控制

也可以在 Actions 页面手动触发（workflow_dispatch），或本地运行：

  python scanner.py                       # 全量 1000..5000
  python scanner.py --start 1000 --end 1060 --out-dir test
