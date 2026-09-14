"""飞书应用 Bot 推送(日报摘要/告警)。

接入流程:
  1. 在飞书开放平台 https://open.feishu.cn 创建企业自建应用
  2. 应用能力勾选「机器人」
  3. 权限管理勾选 im:message:send_as_bot (以应用身份发送消息)
  4. 应用发布上线,在目标群聊中通过群设置→群机器人→添加机器人→选择此应用
  5. 在 config.json -> feishu 段填入 app_id / app_secret / chat_id (群聊 chat_id
     可从群设置→群信息中复制,或在机器人添加完成后从回调 URL 获取)
  6. enabled 设为 true

config.json -> feishu:
  {
    "feishu": {
      "enabled": true,
      "app_id": "cli_xxxx",
      "app_secret": "xxxx",
      "chat_id": "oc_xxxx"
    }
  }

CLI:
  python feishu.py "测试消息"            # 发送文本
  python feishu.py --card "日报卡片json"  # 发送卡片
  python feishu.py --test                # 发送测试卡片
"""

import argparse
import json
import logging
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

import config_store

log = logging.getLogger("quant")

FEISHU_HOST = "https://open.feishu.cn"
TOKEN_URL = FEISHU_HOST + "/open-apis/auth/v3/tenant_access_token/internal"
SEND_MSG_URL = FEISHU_HOST + "/open-apis/im/v1/messages?receive_id_type=chat_id"

DEFAULT_TIMEOUT = 10


def _load_feishu_config():
    """读 config.json -> feishu,缺失返回空字典。"""
    return config_store.get_section("feishu")


class FeishuBot:
    """飞书应用 Bot,自动缓存 tenant_access_token。"""

    def __init__(self, app_id=None, app_secret=None, chat_id=None, timeout=DEFAULT_TIMEOUT):
        cfg = _load_feishu_config()
        self.app_id = app_id or cfg.get("app_id", "")
        self.app_secret = app_secret or cfg.get("app_secret", "")
        self.chat_id = chat_id or cfg.get("chat_id", "")
        self.enabled = bool(cfg.get("enabled", False)) if not app_id else True
        self.timeout = timeout
        # 推送目标列表: 未显式指定 chat_id 时,chat_ids(列表)优先,回落到 [chat_id]
        cfg_ids = cfg.get("chat_ids") if not chat_id else None
        if isinstance(cfg_ids, str):
            cfg_ids = [cfg_ids]
        self.chat_ids = [str(x).strip() for x in (cfg_ids or []) if str(x).strip()]
        if not self.chat_ids and self.chat_id:
            self.chat_ids = [self.chat_id]
        # token 缓存: (token, expire_at)
        self._token = None
        self._token_expire_at = 0.0

    # -------- token --------

    def _get_token(self):
        """获取 tenant_access_token,缓存 100 分钟(飞书默认 2h)。"""
        if self._token and time.time() < self._token_expire_at - 300:
            return self._token
        if not self.app_id or not self.app_secret:
            raise ValueError("feishu app_id/app_secret 未配置")
        body = json.dumps({"app_id": self.app_id, "app_secret": self.app_secret}).encode("utf-8")
        resp = _post_json(TOKEN_URL, body, timeout=self.timeout)
        if resp.get("code") != 0:
            raise RuntimeError(f"获取 token 失败: {resp.get('msg')}")
        self._token = resp["tenant_access_token"]
        self._token_expire_at = time.time() + int(resp.get("expire", 7200))
        log.info("feishu token 已刷新,有效 %ds", resp.get("expire", 7200))
        return self._token

    # -------- 发送 --------

    def get_bot_open_id(self):
        """获取机器人自身的 open_id(调 /bot/v3/info 接口)。"""
        import urllib.request

        token = self._get_token()
        req = urllib.request.Request(
            "https://open.feishu.cn/open-apis/bot/v3/info",
            headers={"Authorization": f"Bearer {token}"},
        )
        raw = urllib.request.urlopen(req, timeout=self.timeout).read().decode("utf-8", "replace")
        data = json.loads(raw)
        if data.get("code") != 0:
            raise RuntimeError(f"获取 bot info 失败: {data.get('msg')}")
        return (data.get("bot") or {}).get("open_id")

    def send_text(self, text, chat_id=None):
        """发送文本消息,返回响应 dict 或 None(失败/未启用)。

        未指定 chat_id 时发到所有 chat_ids(多群广播)。
        """
        return self._broadcast("text", json.dumps({"text": text}), chat_id)

    def send_card(self, card, chat_id=None):
        """发送 interactive 卡片,card 是 dict 或 JSON 字符串。"""
        if isinstance(card, dict):
            card = json.dumps(card, ensure_ascii=False)
        return self._broadcast("interactive", card, chat_id)

    def send_image(self, png_bytes, chat_id=None):
        """发送图片消息。png_bytes 是 PNG 二进制数据。

        流程: 上传到飞书资源 → 得 image_key → 发 image 消息。
        需要权限: im:resource 或 im:resource:upload
        """
        if not self.enabled:
            log.info("feishu 未启用,跳过图片推送")
            return None
        if not (chat_id or self.chat_ids):
            log.warning("feishu chat_id 未配置,跳过图片推送")
            return None
        try:
            token = self._get_token()
            image_key = self._upload_image(png_bytes, token)
            if not image_key:
                return None
            content = json.dumps({"image_key": image_key})
            return self._broadcast("image", content, chat_id)
        except Exception as e:
            log.error("feishu 推送图片异常: %s", e)
            return None

    def _broadcast(self, msg_type, content_str, chat_id=None):
        """单目标直发;未指定目标时发到所有 chat_ids。

        全部目标都尝试发送,返回首个成功响应(无成功时返回最后失败响应)。
        """
        targets = [chat_id] if chat_id else self.chat_ids
        resp = None
        for cid in targets:
            cur = self._send(msg_type, content_str, cid)
            if cur is None:
                continue
            if resp is None or (resp.get("code") != 0 and cur.get("code") == 0):
                resp = cur
        return resp

    def _upload_image(self, png_bytes, token):
        """上传图片到飞书,返回 image_key。"""
        import uuid

        boundary = "----lark" + uuid.uuid4().hex
        parts = [
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"image_type\"\r\n\r\nmessage\r\n".encode(),
            (
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; "
                f"filename=\"chart.png\"\r\nContent-Type: image/png\r\n\r\n"
            ).encode() + png_bytes + b"\r\n",
            f"--{boundary}--\r\n".encode(),
        ]
        body = b"".join(parts)
        req = urllib.request.Request(
            "https://open.feishu.cn/open-apis/im/v1/images",
            data=body,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": f"multipart/form-data; boundary={boundary}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                resp = json.loads(r.read().decode("utf-8"))
            if resp.get("code") != 0:
                log.error("feishu 上传图片失败: %s", resp.get("msg"))
                return None
            return resp.get("data", {}).get("image_key")
        except urllib.error.HTTPError as e:
            log.error("feishu 上传图片 HTTP %d: %s", e.code, e.read().decode("utf-8", "replace")[:200])
            return None
        except Exception as e:
            log.error("feishu 上传图片异常: %s", e)
            return None

    def _send(self, msg_type, content_str, chat_id):
        if not self.enabled:
            log.info("feishu 未启用,跳过推送")
            return None
        target = chat_id or self.chat_id
        if not target:
            log.warning("feishu chat_id 未配置,跳过推送")
            return None
        try:
            token = self._get_token()
            body = json.dumps(
                {"receive_id": target, "msg_type": msg_type, "content": content_str},
                ensure_ascii=False,
            ).encode("utf-8")
            resp = _post_json(SEND_MSG_URL, body, bearer=token, timeout=self.timeout)
            if resp.get("code") != 0:
                log.error("feishu 推送失败: %s", resp.get("msg"))
                return resp
            log.info("feishu 推送成功: msg_type=%s", msg_type)
            return resp
        except Exception as e:
            log.error("feishu 推送异常: %s", e)
            return None


# -------- HTTP --------


def _post_json(url, body, bearer=None, timeout=DEFAULT_TIMEOUT):
    """POST JSON 并返回解析后的 dict。"""
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        log.warning("feishu HTTP %d: %s", e.code, raw[:200])
    return json.loads(raw)


# -------- 卡片构造 --------


def split_card_text(text: str, size: int = 3000) -> list[str]:
    """把长文本按行切成多个卡片 div 内容,避免超长截断丢失。"""
    parts, cur = [], ""
    for line in (text or "").split("\n"):
        if cur and len(cur) + len(line) + 1 > size:
            parts.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        parts.append(cur)
    return parts or [text or ""]


def build_daily_card(stats, cands, ai_summary, now=None):
    """构造每日日报卡片。

    Args:
        stats: dict, market_stats 返回
        cands: list, analyze_candidates 返回
        ai_summary: str, AI 综合分析全文
        now: datetime
    Returns:
        dict 卡片结构(旧版 schema)
    """
    if now is None:
        now = datetime.now()
    date_str = now.strftime("%Y-%m-%d %H:%M")

    # 市场情绪判断
    up = stats.get("up", 0)
    dn = stats.get("down", 0)
    if up > dn * 1.5:
        mood, tmpl = "偏多(普涨)", "red"  # A股惯例:红涨绿跌
    elif dn > up * 1.5:
        mood, tmpl = "偏空(普跌)", "green"  # A股惯例:红涨绿跌
    else:
        mood, tmpl = "震荡", "blue"

    # 候选行(展示前 10,与 daily_scan --top 10 对齐)
    cand_lines = []
    for c in cands[:10]:
        hits = "、".join(c.get("hits", [])[:2]) if c.get("hits") else "-"
        cand_lines.append(
            f"**{c['rank']}. {c['code']} {c['name']}** | 玉姐 {c['score']}分 | "
            f"信号 {c['verdict']} | 命中: {hits}"
        )
    cand_block = "\n".join(cand_lines) if cand_lines else "（无候选）"

    # AI 摘要(超长按 3000 字/段拆多个 div,不截断)
    ai_text = (ai_summary or "").strip()

    ai_text = (ai_summary or "").strip()

    elements = [
        {
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": (
                    f"**市场情绪: {mood}**\n"
                    f"总数 {stats.get('total',0)} | 涨 {up} / 跌 {dn} / 平 {stats.get('flat',0)}\n"
                    f"涨停 {stats.get('limit_up',0)} | 跌停 {stats.get('limit_down',0)} | "
                    f"成交额 {stats.get('total_amount_yi',0):.0f} 亿"
                ),
            },
        },
        {"tag": "hr"},
        {
            "tag": "div",
            "text": {"tag": "lark_md", "content": f"**🎯 玉姐精选 Top {len(cands)}**"},
        },
        {"tag": "div", "text": {"tag": "lark_md", "content": cand_block}},
        {"tag": "hr"},
        {
            "tag": "div",
            "text": {"tag": "lark_md", "content": "**🤖 AI 综合分析**"},
        },
    ]
    elements.extend(
        {"tag": "div", "text": {"tag": "lark_md", "content": chunk}}
        for chunk in split_card_text(ai_text or "(AI 调用失败)")
    )
    return {
        "config": {"wide_screen": True},
        "header": {
            "title": {"tag": "plain_text", "content": f"📈 A股开盘日报 {date_str}"},
            "template": tmpl,
        },
        "elements": elements,
    }


def build_test_card():
    return {
        "config": {"wide_screen": True},
        "header": {
            "title": {"tag": "plain_text", "content": "飞书推送测试"},
            "template": "turquoise",
        },
        "elements": [
            {"tag": "div", "text": {"tag": "lark_md", "content": "✅ 飞书 Bot 配置正常,日报将自动推送至此群聊。"}},
        ],
    }


def build_afterclose_card(stats, picks, sector_lines, ai_summary, now=None):
    """构造盘后复盘卡片。

    Args:
        stats: dict, market_stats 返回
        picks: list, [{code,name,score,hits,rank,pct}, ...] 早盘玉姐精选 + 今日实际涨跌
        sector_lines: list[str], 板块资金流行文本
        ai_summary: str, AI 综合分析全文
        now: datetime
    """
    if now is None:
        now = datetime.now()
    date_str = now.strftime("%Y-%m-%d %H:%M")

    up = stats.get("up", 0)
    dn = stats.get("down", 0)
    if up > dn * 1.5:
        mood, tmpl = "偏多(普涨)", "red"
    elif dn > up * 1.5:
        mood, tmpl = "偏空(普跌)", "green"
    else:
        mood, tmpl = "震荡", "blue"

    pick_lines = []
    for p in picks[:5]:
        hits = "、".join(p.get("hits", [])[:2]) if p.get("hits") else "-"
        pick_lines.append(
            f"**{p['code']} {p['name']}** 玉姐{p['score']}分(命中:{hits})→ 今日 **{p['pct']:+.2f}%**"
        )
    pick_block = "\n".join(pick_lines) if pick_lines else "(无早盘推荐)"
    sector_block = "\n".join(sector_lines) if sector_lines else "(板块资金流抓取失败)"

    ai_text = (ai_summary or "").strip()

    elements = [
        {
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": (
                    f"**市场情绪: {mood}**\n"
                    f"总数 {stats.get('total',0)} | 涨 {up} / 跌 {dn} / 平 {stats.get('flat',0)}\n"
                    f"涨停 {stats.get('limit_up',0)} | 跌停 {stats.get('limit_down',0)} | "
                    f"成交额 {stats.get('total_amount_yi',0):.0f} 亿"
                ),
            },
        },
        {"tag": "hr"},
        {"tag": "div", "text": {"tag": "lark_md", "content": "**💰 板块资金流(全日)**"}},
        {"tag": "div", "text": {"tag": "lark_md", "content": sector_block}},
        {"tag": "hr"},
        {"tag": "div", "text": {"tag": "lark_md", "content": f"**🎯 早盘玉姐精选复盘 Top {len(picks[:5])}**"}},
        {"tag": "div", "text": {"tag": "lark_md", "content": pick_block}},
        {"tag": "hr"},
        {"tag": "div", "text": {"tag": "lark_md", "content": "**🤖 AI 盘后复盘**"}},
    ]
    elements.extend(
        {"tag": "div", "text": {"tag": "lark_md", "content": chunk}}
        for chunk in split_card_text(ai_text or "(AI 调用失败)")
    )
    return {
        "config": {"wide_screen": True},
        "header": {
            "title": {"tag": "plain_text", "content": f"📊 A股盘后复盘 {date_str}"},
            "template": tmpl,
        },
        "elements": elements,
    }


def send_afterclose_to_feishu(stats, picks, sector_lines, ai_summary, now=None):
    """供 daily_scan 盘后复盘调用,推送卡片。失败仅打日志,不抛异常。"""
    try:
        bot = FeishuBot()
        if not bot.enabled:
            print("feishu: 未启用,跳过推送")
            return False
        card = build_afterclose_card(stats, picks, sector_lines, ai_summary, now=now)
        resp = bot.send_card(card)
        return bool(resp and resp.get("code") == 0)
    except Exception as e:
        print(f"feishu: 推送失败 {e}")
        return False


# -------- 主流程接入 --------


def send_daily_to_feishu(stats, cands, ai_summary, now=None):
    """供 daily_scan 调用,推送日报卡片。失败仅打日志,不抛异常。"""
    try:
        bot = FeishuBot()
        if not bot.enabled:
            print("feishu: 未启用,跳过推送")
            return False
        card = build_daily_card(stats, cands, ai_summary, now=now)
        resp = bot.send_card(card)
        return bool(resp and resp.get("code") == 0)
    except Exception as e:
        print(f"feishu: 推送失败 {e}")
        return False


# -------- CLI --------


def main():
    ap = argparse.ArgumentParser(description="飞书推送 CLI")
    ap.add_argument("text", nargs="?", help="要发送的文本")
    ap.add_argument("--card", help="卡片 JSON 字符串(或文件路径)")
    ap.add_argument("--test", action="store_true", help="发送测试卡片")
    args = ap.parse_args()

    if args.test:
        FeishuBot().send_card(build_test_card())
        return
    if args.card:
        p = Path(args.card)
        card = p.read_text(encoding="utf-8") if p.exists() else args.card
        FeishuBot().send_card(card)
        return
    if args.text:
        FeishuBot().send_text(args.text)
        return
    ap.print_help()


if __name__ == "__main__":
    main()
