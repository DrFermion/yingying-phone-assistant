"""安全策略：敏感应用直接拦、敏感操作（支付/删除/发送…）先征得同意、密码类输入框永不代填。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Collection, Iterable, Optional

RISK_OK = "ok"
RISK_CONFIRM = "confirm"
RISK_BLOCK = "block"


@dataclass(frozen=True)
class Risk:
    level: str = RISK_OK
    reason: str = ""

    @property
    def ok(self) -> bool:
        return self.level == RISK_OK


# 绝不自动操作的应用：银行 / 支付 / 两步验证 / 密码管理器（前缀匹配，带点号的子包也会命中）
BLOCKED_PACKAGES = {
    # 国内银行与支付
    "com.icbc": "中国工商银行",
    "com.chinamworld.main": "中国建设银行",
    "com.android.bankabc": "中国农业银行",
    "com.chinamworld.bocmbci": "中国银行",
    "com.cmbchina.ccd.pluto.cmbactivity": "招商银行",
    "cmb.pb": "招商银行",
    "com.bankcomm.Bankcomm": "交通银行",
    "com.unionpay": "云闪付",
    "com.eg.android.AlipayGphone": "支付宝",
    # 海外银行
    "com.chase.sig.android": "Chase",
    "com.bankofamerica.cashpromobile": "Bank of America",
    "com.hsbc.mobilebanking.hsbc": "HSBC",
    "uk.co.hsbc.hsbcukmobilebanking": "HSBC UK",
    "com.barclays.android.barclaysmobilebanking": "Barclays",
    "com.grppl.android.shell.halifax": "Halifax",
    "com.monzo.android": "Monzo",
    "com.revolut.revolut": "Revolut",
    "com.starlingbank.android": "Starling",
    "com.rbs.mobile.android.natwest": "NatWest",
    "uk.co.lloydsbank": "Lloyds",
    "com.santander.app": "Santander",
    # 支付钱包
    "com.google.android.apps.nbu.paisa.user": "Google Pay",
    "com.google.android.apps.walletnfcrel": "Google Wallet",
    "com.samsung.android.spay": "Samsung Pay",
    # 两步验证器
    "com.google.android.apps.authenticator2": "Google Authenticator",
    "com.microsoft.authenticator": "Microsoft Authenticator",
    "com.authy.authy": "Authy",
    "com.duosecurity.duomobile": "Duo Mobile",
    # 密码管理器
    "com.x8bit.bitwarden": "Bitwarden",
    "com.onepassword.android": "1Password",
    "com.agilebits.onepassword": "1Password",
    "com.lastpass.ilock": "LastPass",
    "com.keepassdroid": "KeePassDroid",
}

# 这些词出现在“要被点击的目标”上时，需要用户确认
CONFIRM_KEYWORDS = [
    # 付款 / 交易
    "支付", "付款", "确认支付", "立即支付", "立即付款", "去支付", "确认付款", "转账", "汇款", "提现", "充值",
    "购买", "立即购买", "确认购买", "下单", "提交订单", "确认订单", "确认下单", "打赏", "赞赏", "捐款", "捐赠",
    "pay now", "confirm payment", "proceed to pay", "send money", "transfer money", "checkout",
    "place order", "buy now", "purchase", "subscribe", "donate",
    # 删除 / 不可恢复
    "删除", "永久删除", "彻底删除", "清空", "清除数据", "格式化", "恢复出厂", "卸载", "注销", "退出登录", "退出账号", "解绑",
    "delete", "erase", "wipe", "factory reset", "uninstall", "log out", "sign out", "deactivate", "remove account",
    # 对外发送 / 通讯
    "发送", "发送消息", "发表", "发布", "发帖", "拨打电话", "立即拨打", "呼叫",
    "send message", "publish", "post", "call now",
]

# 焦点在密码 / 验证码类输入框时，永不代填
SENSITIVE_INPUT_HINTS = [
    "密码", "支付密码", "登录密码", "验证码", "校验码", "动态码", "口令",
    "password", "passcode", "pin code", "passcode", "verification code", "security code", "cvv", "cvc", "one-time code", "otp",
]

_ASCII_KW_RE = {}


def _compile_ascii(kw: str):
    pat = _ASCII_KW_RE.get(kw)
    if pat is None:
        pat = re.compile(r"(?<![a-z])%s(?![a-z])" % re.escape(kw.lower()))
        _ASCII_KW_RE[kw] = pat
    return pat


def find_keyword(text: str, keywords: Iterable[str]) -> Optional[str]:
    """在 text 里找敏感词，返回命中的那个（没有则 None）。"""
    low = (text or "").lower()
    if not low:
        return None
    for kw in keywords:
        k = kw.lower()
        if k.isascii():
            if _compile_ascii(k).search(low):
                return kw
        elif k in low:
            return kw
    return None


def blocked_app_label(package: str) -> Optional[str]:
    """包名属于敏感应用则返回中文名，否则 None。"""
    pkg = (package or "").strip()
    if not pkg:
        return None
    for key, label in BLOCKED_PACKAGES.items():
        if pkg == key or pkg.startswith(key + ".") or pkg.lower() == key.lower() or pkg.lower().startswith(key.lower() + "."):
            return label
    return None


class SafetyPolicy:
    """动作评估器。`assess()` 返回 ok / confirm / block 三级。"""

    def __init__(
        self,
        block_sensitive: bool = True,
        confirm_keywords: Optional[Collection[str]] = None,
        input_hints: Optional[Collection[str]] = None,
    ):
        self.block_sensitive = block_sensitive
        self.confirm_keywords = list(CONFIRM_KEYWORDS if confirm_keywords is None else confirm_keywords)
        self.input_hints = list(SENSITIVE_INPUT_HINTS if input_hints is None else input_hints)

    # ------------------------------------------------------------ 工具函数
    def goal_keyword(self, goal: str) -> Optional[str]:
        """任务描述里是否直接点名了敏感操作（只用来提醒，不拦截）。"""
        return find_keyword(goal, self.confirm_keywords)

    def assess(
        self,
        tool: str,
        args: Optional[dict] = None,
        *,
        package: str = "",
        target_label: str = "",
        target_package: str = "",
        focused=None,
        screen_text: str = "",
    ) -> Risk:
        args = args or {}

        # 1) 敏感应用（银行 / 支付 / 2FA / 密码管理器）
        for pkg in (target_package, package):
            label = blocked_app_label(pkg)
            if label:
                reason = "「%s」(%s) 属于敏感应用（银行/支付/两步验证/密码管理器）" % (label, pkg)
                if self.block_sensitive:
                    return Risk(RISK_BLOCK, reason + "，按安全规则不自动操作")
                return Risk(RISK_CONFIRM, reason)

        # 2) 往密码 / 验证码输入框里打字 → 永不代填
        if tool == "input_text" and self.block_sensitive and focused is not None:
            hint_text = " ".join(
                [getattr(focused, "hint", "") or "", getattr(focused, "label", "") or "", getattr(focused, "resource_id", "") or ""]
            )
            kw = find_keyword(hint_text, self.input_hints)
            if kw or getattr(focused, "password", False):
                shown = kw or "password"
                return Risk(RISK_BLOCK, "当前焦点是密码/验证码类输入框（命中「%s」），按安全规则不代填，需要用户本人输入" % shown)

        # 3) 点击敏感目标 → 需要确认
        if tool in ("tap", "long_press", "tap_text"):
            kw = find_keyword(target_label, self.confirm_keywords)
            if kw:
                return Risk(RISK_CONFIRM, "要操作的目标「%s」包含敏感词「%s」" % (target_label[:40], kw))

        # 4) 打开非常规链接
        if tool == "open_url":
            url = str(args.get("url", ""))
            if not re.match(r"^https?://", url, re.I):
                return Risk(RISK_CONFIRM, "要打开的链接不是 http(s): %s" % url[:80])

        return Risk(RISK_OK)
