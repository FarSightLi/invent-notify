#!/usr/bin/env python3
"""创业板指 / 红利低波 比值轮动信号监测。

x = 创业板指(399006) / 红利低波(H30269)
x < 0.19  -> 全仓创业板ETF 159915
x > 0.34  -> 全仓红利低波ETF 512890
其余为观望，不推送。

交易日 09:30-11:30、13:00-15:00 由 launchd 每 30 分钟触发一次。
"""

import argparse
import json
import smtplib
import sys
import urllib.request
from datetime import datetime, time
from email.header import Header
from email.mime.text import MIMEText
from email.utils import formataddr
from pathlib import Path
from time import sleep
from zoneinfo import ZoneInfo

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
STATE_PATH = BASE_DIR / "state.json"
LOG_DIR = BASE_DIR / "logs"

CN_TZ = ZoneInfo("Asia/Shanghai")
SINA_URL = "https://hq.sinajs.cn/list={code}"
CSINDEX_URL = "https://www.csindex.com.cn/csindex-home/perf/index-perf-oneday?indexCode={code}"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"
SINA_HEADERS = {"User-Agent": UA, "Referer": "https://finance.sina.com.cn"}
CSINDEX_HEADERS = {"User-Agent": UA, "Referer": "https://www.csindex.com.cn/"}
FAILURE_ALERT_THRESHOLD = 3
FETCH_ATTEMPTS = 3
FETCH_RETRY_DELAY = 2


def log(msg):
    LOG_DIR.mkdir(exist_ok=True)
    line = f"[{datetime.now(CN_TZ):%Y-%m-%d %H:%M:%S}] {msg}"
    print(line)
    with open(LOG_DIR / f"strategy-{datetime.now(CN_TZ):%Y%m%d}.log", "a") as f:
        f.write(line + "\n")


def load_config():
    with open(CONFIG_PATH) as f:
        return json.load(f)


def fetch_sina(inst):
    """新浪行情：创业板指等交易所指数。"""
    req = urllib.request.Request(SINA_URL.format(code=inst["quote_code"]), headers=SINA_HEADERS)
    with urllib.request.urlopen(req, timeout=10) as resp:
        text = resp.read().decode("gbk")
    p = text.split('"')[1].split(",")
    if len(p) < 32 or not p[3]:
        raise RuntimeError(f"新浪行情为空: {inst['quote_code']}")
    price, pre_close = float(p[3]), float(p[2])
    pct = (price / pre_close - 1) * 100 if pre_close else 0.0
    quote_time = datetime.strptime(f"{p[30]} {p[31]}", "%Y-%m-%d %H:%M:%S").replace(tzinfo=CN_TZ)
    return p[0], inst["index_code"], price, pct, quote_time


def fetch_csindex(inst):
    """中证官网实时行情：红利低波 H30269 等中证指数。"""
    req = urllib.request.Request(
        CSINDEX_URL.format(code=inst["quote_code"]), headers=CSINDEX_HEADERS
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        d = json.loads(resp.read())
    header = (d.get("data") or {}).get("intraDayHeader")
    if not header or not header.get("current"):
        raise RuntimeError(f"中证行情为空: {inst['quote_code']}")
    quote_time = datetime.strptime(
        f"{header['tradeDate']} {header['tradeTime']}", "%Y-%m-%d %H:%M:%S"
    ).replace(tzinfo=CN_TZ)
    return inst["name"], inst["index_code"], header["current"], header["changePct"], quote_time


def fetch_quote(inst):
    """返回 (名称, 代码, 最新价, 涨跌幅%, 行情时间)。"""
    if inst["source"] == "sina":
        return fetch_sina(inst)
    if inst["source"] == "csindex":
        return fetch_csindex(inst)
    raise RuntimeError(f"未知行情源: {inst['source']}")


def fetch_quote_retry(inst):
    """取数失败时短重试，仍失败则抛出最后一次异常。"""
    last_exc = None
    for attempt in range(1, FETCH_ATTEMPTS + 1):
        try:
            return fetch_quote(inst)
        except Exception as exc:
            last_exc = exc
            if attempt < FETCH_ATTEMPTS:
                log(f"取数重试 {attempt}/{FETCH_ATTEMPTS - 1}（{inst['name']}）：{exc}")
                sleep(FETCH_RETRY_DELAY)
    raise last_exc


def in_check_window(cfg, now):
    minute = now.time().replace(second=0, microsecond=0)
    for start, end in cfg["check_windows"]:
        if time.fromisoformat(start) <= minute <= time.fromisoformat(end):
            return True
    return False


def send_mail(cfg, subject, body):
    mail = cfg["mail"]
    if not mail.get("auth_code"):
        raise RuntimeError("config.json 里 mail.auth_code 未填写（QQ 邮箱 SMTP 授权码）")
    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"] = Header(subject, "utf-8")
    msg["From"] = formataddr((str(Header("策略监测", "utf-8")), mail["sender"]))
    msg["To"] = ", ".join(mail["recipient"])
    with smtplib.SMTP_SSL(mail["smtp_host"], mail["smtp_port"], timeout=20) as smtp:
        smtp.login(mail["sender"], mail["auth_code"])
        smtp.sendmail(mail["sender"], mail["recipient"], msg.as_string())


def build_signal(cfg, cyb, div):
    low = cfg["thresholds"]["cyb_ratio_low"]
    high = cfg["thresholds"]["cyb_ratio_high"]
    x = cyb["price"] / div["price"]
    cyb_etf = cfg["instruments"]["cyb"]["etf"]
    div_etf = cfg["instruments"]["dividend"]["etf"]
    if x < low:
        return x, f"全仓买入 创业板ETF {cyb_etf}", f"【买入信号】创业板ETF {cyb_etf} x={x:.4f}"
    if x > high:
        return x, f"全仓买入 红利低波ETF {div_etf}", f"【买入信号】红利低波ETF {div_etf} x={x:.4f}"
    return x, None, None


def format_body(cfg, x, action, cyb, div, quote_time, now):
    low = cfg["thresholds"]["cyb_ratio_low"]
    high = cfg["thresholds"]["cyb_ratio_high"]
    lines = [
        f"动作：{action}",
        "",
        f"x = 创业板指 / 红利低波 = {x:.4f}",
        f"阈值：< {low} 买创业板ETF，> {high} 买红利低波ETF",
        "",
        f"{cyb['name']} {cyb['code']}：{cyb['price']:.2f}  ({cyb['pct']:+.2f}%)",
        f"{div['name']} {div['code']}：{div['price']:.2f}  ({div['pct']:+.2f}%)",
        "",
        f"行情时间：{quote_time:%Y-%m-%d %H:%M}",
        f"检测时间：{now:%Y-%m-%d %H:%M}",
    ]
    return "\n".join(lines)


def save_state(state):
    with open(STATE_PATH, "w") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def load_state():
    if STATE_PATH.exists():
        with open(STATE_PATH) as f:
            return json.load(f)
    return {}


def notify_failure(cfg, exc):
    """累计连续失败次数；每满 3 次发一封告警邮件。"""
    now = datetime.now(CN_TZ)
    state = load_state()
    count = state.get("consecutive_failures", 0) + 1
    state["consecutive_failures"] = count
    state["last_failure"] = f"{now:%Y-%m-%d %H:%M} {exc}"
    save_state(state)
    if count % FAILURE_ALERT_THRESHOLD:
        return
    try:
        send_mail(
            cfg,
            f"【监测异常】已连续 {count} 次取数失败",
            f"策略监测脚本连续 {count} 次执行失败，期间无法计算 x，请检查数据源或网络。\n\n"
            f"最近一次错误：{exc}\n"
            f"最近成功检测：{state.get('last_check', '无')}\n"
            f"最近 x：{state.get('last_x', '无')}\n"
            f"当前时间：{now:%Y-%m-%d %H:%M}",
        )
        log(f"失败告警邮件已发送（连续 {count} 次失败）")
    except Exception as mail_exc:
        log(f"失败告警邮件发送失败：{mail_exc}")


def run(cfg, force=False, dry_run=False):
    now = datetime.now(CN_TZ)

    if not force and not in_check_window(cfg, now):
        log(f"非检测时段（{now:%H:%M}），跳过")
        return 0

    cyb_raw = fetch_quote_retry(cfg["instruments"]["cyb"])
    div_raw = fetch_quote_retry(cfg["instruments"]["dividend"])
    cyb = dict(zip(("name", "code", "price", "pct", "quote_time"), cyb_raw))
    div = dict(zip(("name", "code", "price", "pct", "quote_time"), div_raw))

    if cyb["quote_time"].date() != now.date() or div["quote_time"].date() != now.date():
        log(
            f"非交易日或行情日期不是当天（创业板 {cyb['quote_time']:%Y-%m-%d}，"
            f"红利低波 {div['quote_time']:%Y-%m-%d}），跳过"
        )
        return 0

    if cyb["price"] <= 0 or div["price"] <= 0:
        log(f"行情价格异常（创业板={cyb['price']}，红利低波={div['price']}），跳过")
        return 1

    x, action, subject = build_signal(cfg, cyb, div)
    log(f"x={x:.4f} 创业板={cyb['price']:.2f} 红利低波={div['price']:.2f} 信号={action or '观望'}")

    state = load_state()
    today_str = f"{now:%Y-%m-%d}"
    daily = state.get("today") or {}
    if daily.get("date") != today_str:
        daily = {"date": today_str, "checks": 0, "signals": 0, "x_min": x, "x_max": x}
    daily["checks"] += 1
    if action:
        daily["signals"] += 1
    daily["x_min"] = min(daily["x_min"], x)
    daily["x_max"] = max(daily["x_max"], x)
    state["today"] = daily
    state.update(
        {
            "last_check": f"{now:%Y-%m-%d %H:%M}",
            "last_x": round(x, 4),
            "last_cyb": cyb["price"],
            "last_dividend": div["price"],
            "last_action": action,
            "consecutive_failures": 0,
        }
    )

    if action is None:
        if not cfg.get("notify_on_watch", False):
            if not dry_run:
                save_state(state)
            return 0
        subject = f"【观望】x={x:.4f} 未触发"
        action = "观望，不操作"

    body = format_body(cfg, x, action, cyb, div, cyb["quote_time"], now)

    if dry_run:
        log(f"[dry-run] {subject}\n{body}")
        return 0

    try:
        send_mail(cfg, subject, body)
        log(f"邮件已发送：{subject}")
        state["last_notify"] = f"{now:%Y-%m-%d %H:%M}"
    except Exception as exc:
        log(f"邮件发送失败：{exc}")
        save_state(state)
        return 1

    save_state(state)
    return 0


def send_test(cfg):
    now = datetime.now(CN_TZ)
    send_mail(
        cfg,
        "【测试】策略监测邮件通道正常",
        f"这是一封测试邮件。\n\n发送时间：{now:%Y-%m-%d %H:%M}\n"
        f"监测标的：创业板指 399006 / 红利低波 H30269\n"
        f"触发阈值：x < {cfg['thresholds']['cyb_ratio_low']} 买 159915，"
        f"x > {cfg['thresholds']['cyb_ratio_high']} 买 512890",
    )
    log("测试邮件已发送")


def send_summary(cfg, force=False):
    """收盘汇总：发一封邮件总结当日两个指数、x、信号及盘中检测情况。"""
    now = datetime.now(CN_TZ)
    today_str = f"{now:%Y-%m-%d}"
    state = load_state()
    if not force and state.get("summary_sent_date") == today_str:
        log("今日收盘汇总已发送，跳过")
        return 0

    cyb_raw = fetch_quote_retry(cfg["instruments"]["cyb"])
    div_raw = fetch_quote_retry(cfg["instruments"]["dividend"])
    cyb = dict(zip(("name", "code", "price", "pct", "quote_time"), cyb_raw))
    div = dict(zip(("name", "code", "price", "pct", "quote_time"), div_raw))

    if cyb["quote_time"].date() != now.date() or div["quote_time"].date() != now.date():
        log(
            f"非交易日或行情日期不是当天（创业板 {cyb['quote_time']:%Y-%m-%d}，"
            f"红利低波 {div['quote_time']:%Y-%m-%d}），不发收盘汇总"
        )
        return 0

    if cyb["price"] <= 0 or div["price"] <= 0:
        log(f"行情价格异常（创业板={cyb['price']}，红利低波={div['price']}），不发收盘汇总")
        return 1

    low = cfg["thresholds"]["cyb_ratio_low"]
    high = cfg["thresholds"]["cyb_ratio_high"]
    x = cyb["price"] / div["price"]
    if x < low:
        status = f"已触发：买入 创业板ETF {cfg['instruments']['cyb']['etf']}"
    elif x > high:
        status = f"已触发：买入 红利低波ETF {cfg['instruments']['dividend']['etf']}"
    else:
        status = (
            f"观望（距下沿 {low} 还有 {(x / low - 1) * 100:.1f}%，"
            f"距上沿 {high} 还有 {(high / x - 1) * 100:.1f}%）"
        )

    daily = state.get("today") or {}
    lines = [
        f"日期：{now:%Y-%m-%d}",
        "",
        f"{cyb['name']} {cyb['code']}：{cyb['price']:.2f}  ({cyb['pct']:+.2f}%)",
        f"{div['name']} {div['code']}：{div['price']:.2f}  ({div['pct']:+.2f}%)",
        f"x = {x:.4f}",
        f"策略状态：{status}",
        "",
        f"今日盘中检测：{daily.get('checks', 0)} 次，信号触发：{daily.get('signals', 0)} 次",
        f"今日 x 区间：{daily.get('x_min', x):.4f} ~ {daily.get('x_max', x):.4f}",
        "",
        f"行情时间：{cyb['quote_time']:%Y-%m-%d %H:%M}",
        f"汇总时间：{now:%Y-%m-%d %H:%M}",
    ]
    subject = f"【每日汇总】{now:%Y-%m-%d} x={x:.4f} {'已触发' if x < low or x > high else '观望'}"
    send_mail(cfg, subject, "\n".join(lines))
    state["summary_sent_date"] = today_str
    save_state(state)
    log(f"收盘汇总邮件已发送：{subject}")
    return 0


def main():
    parser = argparse.ArgumentParser(description="创业板/红利低波 比值轮动信号监测")
    parser.add_argument(
        "--force", action="store_true", help="忽略交易时段限制，立即检测（配合 --summary 强制重发当日汇总）"
    )
    parser.add_argument("--dry-run", action="store_true", help="只打印不发邮件")
    parser.add_argument("--test", action="store_true", help="发送一封测试邮件验证通道")
    parser.add_argument("--summary", action="store_true", help="发送收盘汇总邮件")
    args = parser.parse_args()

    cfg = load_config()
    try:
        if args.test:
            send_test(cfg)
            return 0
        if args.summary:
            return send_summary(cfg, force=args.force)
        return run(cfg, force=args.force, dry_run=args.dry_run)
    except Exception as exc:
        log(f"执行失败：{exc}")
        notify_failure(cfg, exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
