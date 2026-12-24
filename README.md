# 创业板 / 红利低波 比值轮动信号监测

个人投资策略的定时信号器。**只负责算数 + 通知，不自动交易**，收到邮件后由你自己下单。

## 策略

```
x = 创业板指(399006) / 红利低波(H30269)

x < 0.19  -> 全仓 创业板ETF 159915
x > 0.34  -> 全仓 红利低波ETF 512890
0.19 ~ 0.34 -> 观望，不推送
```

- 数据源：创业板指 399006 取新浪行情接口，红利低波 H30269 取中证指数官网实时行情接口（东方财富接口不稳定，已弃用）
   - 新浪 `https://hq.sinajs.cn/list=sz399006`（需 Referer，GBK 编码）
   - 中证官网 `https://www.csindex.com.cn/csindex-home/perf/index-perf-oneday?indexCode=H30269`
   - 换源改 `config.json` 的 `instruments.<标的>.source`（`sina` / `csindex`）和 `quote_code`
- 检测时间：交易日 09:30–11:30、13:00–15:00，每 30 分钟一次（共 10 次）；11:30、15:00 两次按整分钟计入，launchd 晚几秒启动不会跳过
- 收盘汇总：交易日 15:05 发一封当日汇总邮件（两个指数收盘点位、x、距离阈值、盘中检测/触发次数、当日 x 区间）；15:05 失败时 15:15 自动重试，当日已发送则跳过
- 非交易日、非交易时段、行情日期不是当天，脚本自动跳过
- 进入买入区间后，每次检测都发邮件提醒

## 文件

| 文件 | 说明 |
|---|---|
| `strategy.py` | 主脚本，纯标准库，无第三方依赖 |
| `config.example.json` | 配置模板（邮箱为占位符，无授权码） |
| `config.json` | 实际配置（含邮箱授权码，已 gitignore，不入库） |
| `com.lls.cyb-dividend-monitor.plist` | launchd 定时检测（10 次盘中检查） |
| `com.lls.cyb-dividend-summary.plist` | launchd 定时收盘汇总（交易日 15:05，失败 15:15 重试） |
| `state.json` | 运行时记录最近一次检测结果 |
| `logs/` | 按天切分的运行日志 |

## 首次配置

1. 登录 QQ 邮箱网页版 → 设置 → 账户 → 开启「POP3/SMTP 服务」→ 生成**授权码**
2. 复制 `config.example.json` 为 `config.json`，填 `mail.sender`、`mail.auth_code`、`mail.recipient`
3. 验证邮件通道：

```bash
cd ~/MyPrivate/invest
/opt/homebrew/bin/python3 strategy.py --test
```

手机上收到测试邮件即通道正常。

## 安装定时任务

```bash
cp ~/MyPrivate/invest/invest-monitor/com.lls.cyb-dividend-*.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.lls.cyb-dividend-monitor.plist
launchctl load ~/Library/LaunchAgents/com.lls.cyb-dividend-summary.plist
launchctl list | grep cyb-dividend
```

卸载：

```bash
launchctl unload ~/Library/LaunchAgents/com.lls.cyb-dividend-monitor.plist
launchctl unload ~/Library/LaunchAgents/com.lls.cyb-dividend-summary.plist
rm ~/Library/LaunchAgents/com.lls.cyb-dividend-*.plist
```

## 手动运行

```bash
# 立即检测一次（忽略交易时段限制，只看不发）
/opt/homebrew/bin/python3 strategy.py --force --dry-run

# 立即检测并按结果发邮件
/opt/homebrew/bin/python3 strategy.py --force

# 发测试邮件
/opt/homebrew/bin/python3 strategy.py --test

# 立即发一封收盘汇总（仅交易日行情有效；当日已发过则跳过）
/opt/homebrew/bin/python3 strategy.py --summary

# 强制重发当日收盘汇总
/opt/homebrew/bin/python3 strategy.py --force --summary
```

## 查看运行情况

```bash
# 今天有没有正常跑
tail -20 ~/MyPrivate/invest/invest-monitor/logs/strategy-$(date +%Y%m%d).log

# launchd 任务状态
launchctl list | grep cyb-dividend
```

`launchctl list` 第一列是上次退出码，第二列是 PID，`0` 表示正常结束。

## 失败告警

- 单次取数失败会间隔 2 秒重试 2 次（共 3 次尝试），仍失败才记一次失败
- 取数/计算连续失败（网络断了、数据源改了）不立刻打扰，累计到**第 3 次**才发一封「【监测异常】已连续 3 次取数失败」邮件；之后每再失败 3 次（6、9…）提醒一次
- 任意一次检测成功会把 `state.json` 里的 `consecutive_failures` 清零
- 邮件发送本身失败只写日志（发不出邮件就没法再发告警邮件），不会重复重试

## 注意

- 电脑休眠期间错过的触发，唤醒后 launchd 会合并补触发一次：09:30–15:00 之间唤醒会立即补检一次，早于 09:30 则 09:30 正常触发，晚于 15:05 当天唤醒由收盘汇总补发。关机期间错过的触发不补。这是「每隔 30 分钟看一眼」的监测工具，不是交易系统。
- 阈值、标的都改 `config.json`，改完不用重新加载 launchd。
