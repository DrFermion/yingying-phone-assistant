package com.yingying.phoneassistant;

import java.util.Arrays;
import java.util.List;
import java.util.Locale;
import java.util.regex.Pattern;

/**
 * 安全策略（与电脑端 yyphone/safety.py 同一套三层规则）：
 *  1) 银行 / 支付 / 两步验证 / 密码管理器类应用：整类拦截
 *  2) 点击目标含「支付 / 删除 / 发送 / 下单…」：需要用户确认
 *  3) 焦点在密码 / 验证码输入框：永不代填
 */
public class SafetyPolicy {

    public static final int RISK_OK = 0;
    public static final int RISK_CONFIRM = 1;
    public static final int RISK_BLOCK = 2;

    public static class Risk {
        public final int level;
        public final String reason;

        public Risk(int level, String reason) {
            this.level = level;
            this.reason = reason;
        }
    }

    /** 敏感应用：包名前缀 → 中文名 */
    private static final String[][] BLOCKED_PACKAGES = {
            {"com.icbc", "中国工商银行"}, {"com.chinamworld.main", "中国建设银行"},
            {"com.android.bankabc", "中国农业银行"}, {"com.chinamworld.bocmbci", "中国银行"},
            {"com.cmbchina.ccd.pluto.cmbactivity", "招商银行"}, {"cmb.pb", "招商银行"},
            {"com.bankcomm.Bankcomm", "交通银行"}, {"com.unionpay", "云闪付"},
            {"com.eg.android.AlipayGphone", "支付宝"},
            {"com.chase.sig.android", "Chase"}, {"com.bankofamerica.cashpromobile", "Bank of America"},
            {"com.hsbc.mobilebanking.hsbc", "HSBC"}, {"uk.co.hsbc.hsbcukmobilebanking", "HSBC UK"},
            {"com.barclays.android.barclaysmobilebanking", "Barclays"}, {"com.grppl.android.shell.halifax", "Halifax"},
            {"com.monzo.android", "Monzo"}, {"com.revolut.revolut", "Revolut"},
            {"com.starlingbank.android", "Starling"}, {"com.rbs.mobile.android.natwest", "NatWest"},
            {"uk.co.lloydsbank", "Lloyds"}, {"com.santander.app", "Santander"},
            {"com.google.android.apps.nbu.paisa.user", "Google Pay"}, {"com.google.android.apps.walletnfcrel", "Google Wallet"},
            {"com.samsung.android.spay", "Samsung Pay"},
            {"com.google.android.apps.authenticator2", "Google Authenticator"},
            {"com.microsoft.authenticator", "Microsoft Authenticator"}, {"com.authy.authy", "Authy"},
            {"com.duosecurity.duomobile", "Duo Mobile"},
            {"com.x8bit.bitwarden", "Bitwarden"}, {"com.onepassword.android", "1Password"},
            {"com.agilebits.onepassword", "1Password"}, {"com.lastpass.ilock", "LastPass"},
            {"com.keepassdroid", "KeePassDroid"},
    };

    /** 点击目标上出现这些词 → 需要确认 */
    private static final String[] CONFIRM_KEYWORDS = {
            "支付", "付款", "确认支付", "立即支付", "立即付款", "去支付", "确认付款", "转账", "汇款", "提现", "充值",
            "购买", "立即购买", "确认购买", "下单", "提交订单", "确认订单", "确认下单", "打赏", "赞赏", "捐款", "捐赠",
            "pay now", "confirm payment", "proceed to pay", "send money", "transfer money", "checkout",
            "place order", "buy now", "purchase", "subscribe", "donate",
            "删除", "永久删除", "彻底删除", "清空", "清除数据", "格式化", "恢复出厂", "卸载", "注销", "退出登录", "退出账号", "解绑",
            "delete", "erase", "wipe", "factory reset", "uninstall", "log out", "sign out", "deactivate", "remove account",
            "发送", "发送消息", "发表", "发布", "发帖", "拨打电话", "立即拨打", "呼叫",
            "send message", "publish", "post", "call now",
    };

    /** 焦点输入框的提示/文字/资源 id 含这些词 → 不代填 */
    private static final String[] INPUT_HINTS = {
            "密码", "支付密码", "登录密码", "验证码", "校验码", "动态码", "口令",
            "password", "passcode", "pin code", "verification code", "security code", "cvv", "cvc", "one-time code", "otp",
    };

    private static final List<String> ASCII_KWS = Arrays.asList(
            "pay now", "confirm payment", "proceed to pay", "send money", "transfer money", "checkout", "place order",
            "buy now", "purchase", "subscribe", "donate", "delete", "erase", "wipe", "factory reset", "uninstall",
            "log out", "sign out", "deactivate", "remove account", "send message", "publish", "post", "call now",
            "password", "passcode", "pin code", "verification code", "security code", "cvv", "cvc", "one-time code", "otp");

    public static final SafetyPolicy INSTANCE = new SafetyPolicy();

    public static String blockedAppLabel(String pkg) {
        if (pkg == null || pkg.trim().isEmpty()) return null;
        String p = pkg.trim();
        String pl = p.toLowerCase(Locale.ROOT);
        for (String[] pair : BLOCKED_PACKAGES) {
            String key = pair[0];
            String kl = key.toLowerCase(Locale.ROOT);
            if (p.equals(key) || pl.equals(kl) || pl.startsWith(kl + ".")) return pair[1];
        }
        return null;
    }

    public static boolean isAscii(String s) {
        for (int i = 0; i < s.length(); i++) if (s.charAt(i) > 127) return false;
        return true;
    }

    /** 在 text 里找敏感词；返回命中的那个或 null。英文按词边界，中文子串。 */
    public static String findKeyword(String text, String[] keywords) {
        if (text == null || text.isEmpty()) return null;
        String low = text.toLowerCase(Locale.ROOT);
        for (String kw : keywords) {
            String k = kw.toLowerCase(Locale.ROOT);
            if (isAscii(k)) {
                Pattern p = Pattern.compile("(?<![a-z])" + Pattern.quote(k) + "(?![a-z])");
                if (p.matcher(low).find()) return kw;
            } else if (low.contains(k)) {
                return kw;
            }
        }
        return null;
    }

    public String goalKeyword(String goal) {
        return findKeyword(goal, CONFIRM_KEYWORDS);
    }

    /** 当前包 / 目标包是否敏感；返回中文名或 null */
    public String blockedFor(String pkg, String targetPkg) {
        String a = blockedAppLabel(targetPkg);
        if (a != null) return a + "(" + targetPkg + ")";
        String b = blockedAppLabel(pkg);
        if (b != null) return b + "(" + pkg + ")";
        return null;
    }

    public Risk assess(String tool, String pkg, String targetLabel, String targetPkg, UiTree.UIElement focused) {
        // 1) 敏感应用
        String blocked = blockedFor(pkg, targetPkg);
        if (blocked != null) {
            return new Risk(RISK_BLOCK, "「" + blocked + "」属于敏感应用（银行/支付/两步验证/密码管理器），按安全规则不自动操作");
        }
        // 2) 密码 / 验证码输入框
        if ("input_text".equals(tool) && focused != null) {
            String hintText = (focused.hint == null ? "" : focused.hint) + " " + focused.label() + " " + focused.viewId;
            String kw = findKeyword(hintText, INPUT_HINTS);
            if (kw != null || focused.password) {
                return new Risk(RISK_BLOCK, "当前焦点是密码/验证码类输入框（命中「" + (kw == null ? "password" : kw)
                        + "」），按安全规则不代填，需要用户本人输入");
            }
        }
        // 3) 点击敏感目标
        if (("tap".equals(tool) || "long_press".equals(tool) || "tap_text".equals(tool)) && targetLabel != null) {
            String kw = findKeyword(targetLabel, CONFIRM_KEYWORDS);
            if (kw != null) {
                String shown = targetLabel.length() > 40 ? targetLabel.substring(0, 40) : targetLabel;
                return new Risk(RISK_CONFIRM, "要操作的目标「" + shown + "」包含敏感词「" + kw + "」");
            }
        }
        return new Risk(RISK_OK, "");
    }
}
