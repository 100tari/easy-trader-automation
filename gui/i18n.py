"""Internationalization (i18n) module for PyQt6 desktop application.

Provides dictionary-based translations between English and Persian (Farsi),
along with a singleton I18nManager to broadcast language change events across UI widgets.
"""

from PyQt6.QtCore import QObject, pyqtSignal

# Master translation dictionary: English -> Persian
FA_TRANSLATIONS: dict[str, str] = {
    # Main Window & Tabs
    "EasyTrader Race-to-Open": "سرخطی و دیده‌بان صف ایزی‌تریدر",
    "Race-to-Open": "سرخطی (گشایش بازار)",
    "Queue Watch": "دیده‌بان صف",
    "Save": "ذخیره",
    "Save Profile": "ذخیره پروفایل",
    "Save As...": "ذخیره به عنوان...",
    "Delete Profile": "حذف پروفایل",
    "Save Profile As": "ذخیره پروفایل با نام جدید",
    "Profile name:": "نام پروفایل:",
    "Delete profile '{name}'?": "آیا از حذف پروفایل «{name}» اطمینان دارید؟",
    "Language": "زبان",
    "English": "English",
    "Persian": "فارسی",

    # Accounts Panel
    "Accounts": "حساب‌های کاربری",
    "+ Add Account": "+ افزودن حساب",
    "- Remove Account": "- حذف حساب",
    "Log in": "ورود به حساب",
    "valid": "معتبر",
    "needs login": "نیاز به ورود",
    "valid until": "معتبر تا",
    "Account #{account_idx}": "حساب شماره {account_idx}",
    "Account #{account_idx} — {detail}": "حساب شماره {account_idx} — {detail}",
    "Account #{account_idx} — needs login": "حساب شماره {account_idx} — نیاز به ورود",
    "Remove account #{num} and its saved token?": "آیا حساب شماره {num} و توکن ذخیره‌شده آن حذف شود؟",
    "At least one account is required.": "حداقل وجود یک حساب الزامی است.",

    # Target Orders Panel
    "Target Orders": "سفارش‌های هدف",
    "🔄 Refresh TSE": "🔄 به‌روزرسانی بورس",
    "Re-fetch latest TSE prices, limits, and details for all orders": "دریافت مجدد آخرین قیمت‌ها، دامنه‌ها و مشخصات از بورس تهران",
    "+ Add Order": "+ افزودن سفارش",
    "- Remove Selected": "- حذف سفارش انتخابی",
    "Symbol": "نماد",
    "Name": "نام شرکت",
    "ISIN (Optional)": "شناسه بین‌المللی (ISIN)",
    "Show ISIN": "نمایش شناسهٔ ISIN",
    "Price": "قیمت",
    "Qty": "حجم",
    "Side": "سمت",
    "Actions": "عملیات",
    "BUY": "خرید",
    "SELL": "فروش",
    "Buy": "خرید",
    "Sell": "فروش",
    "Max Limit": "سقف قیمت",
    "Min Limit": "کف قیمت",
    "Delete this order": "حذف این سفارش",

    # Run Panel
    "Run": "اجرا",
    "Ramp start": "شروع آماده‌سازی (Ramp)",
    "Target open": "زمان گشایش بازار (Target Open)",
    "Rate/sec": "نرخ ارسال در ثانیه",
    "Order cap": "سقف سفارش‌های موفق",
    "Failure breaker": "حد خطای متوالی",
    "Run Now": "اجرای فوری",
    "Skip the ramp/target wait and submit orders immediately": "ارسال فوری سفارش‌ها بدون معطلی برای زمان گشایش",
    "Stop": "توقف",
    "Terminate the running script": "توقف فرآیند در حال اجرا",
    "Stop sending": "توقف ارسال",
    "Stops new submissions; cannot cancel broker orders.": "ارسال سفارش تازه متوقف می‌شود، اما سفارش‌های ارسال‌شده به کارگزاری لغو نمی‌شوند.",
    "Stop sending cannot cancel broker orders.": "توقف ارسال، سفارش‌های ارسال‌شده به کارگزاری را لغو نمی‌کند.",
    "Reconcile opening run": "تأیید بررسی سفارش‌ها",
    "Have you checked orders and fills in every configured broker account and resolved any duplicates?":
        "آیا وضعیت سفارش‌ها و معاملات انجام‌شده را در همهٔ حساب‌های کارگزاری بررسی کرده‌اید و تکلیف سفارش‌های تکراری روشن شده است؟",
    "Reconcile the previous opening run before starting again.": "پیش از اجرای دوباره، وضعیت سفارش‌های اجرای قبلی را در کارگزاری بررسی کنید.",
    "Cannot run": "امکان اجرا نیست",
    "Configure at least one account.": "دست‌کم یک حساب تنظیم کنید.",
    "Now, after warm-up": "همین حالا، پس از آماده‌سازی",
    "Live broker orders": "ارسال سفارش واقعی به کارگزاری",
    "When": "زمان ارسال",
    "Configured accounts": "حساب‌های تنظیم‌شده",
    "Rials": "ریال",
    "Fixed": "ثابت",
    "Daily ceiling": "سقف قیمت روز",
    "Daily floor": "کف قیمت روز",
    "Later submissions may use smaller quantities (configured volume stepping).":
        "با توجه به تنظیمات کاهش پلکانی، ممکن است حجم سفارش‌های بعدی کمتر باشد.",
    "Confirm live opening run": "تأیید ارسال سفارش واقعی",
    "Live opening run": "ارسال سفارش واقعی",
    "Closing stops new submissions. It cannot cancel orders already sent to the broker. Proceed?":
        "با بستن برنامه، سفارش تازه‌ای ارسال نمی‌شود. سفارش‌هایی که به کارگزاری رسیده‌اند لغو نمی‌شوند. برنامه را ببندید؟",
    "History": "تاریخچه",
    "Log": "لاگ رویدادها",

    # Queue Watch Panel
    "Dry-run": "حالت آزمایشی (Dry-run)",
    "Live": "معاملهٔ واقعی",
    "Idle": "متوقف",
    "Stopped (error)": "متوقف به‌دلیل خطا",
    "Running: {mode}": "در حال اجرا: {mode}",
    "Save state": "ذخیرهٔ تنظیمات",
    "Reload": "بارگذاری دوباره",
    "Action": "نوع عملیات",
    "Arm watch": "فعال‌کردن دیده‌بان",
    "Mode: {mode}\nSymbol: {symbol} ({isin})\nAction: {action}\nOrder size: {qty:,} shares\nAccount: #{account}":
        "حالت: {mode}\nنماد: {symbol} ({isin})\nعملیات: {action}\nحجم سفارش: {qty:,} سهم\nحساب شمارهٔ {account}",
    "Session:": "بازه بازار:",
    "to": "تا",
    "+ Add Watch": "+ افزودن دیده‌بان",
    "Start Watcher": "شروع دیده‌بان",
    "Stop Watcher": "توقف دیده‌بان",
    "ID": "شناسه",
    "Thresholds": "آستانه‌ها",
    "Size": "حجم",
    "Account": "حساب",
    "Status": "وضعیت",
    "Queue Vol": "حجم صف",
    "Source": "منبع دیتا",
    "Armed": "مسلح",
    "Edit": "ویرایش",
    "Delete": "حذف",
    "WAITING": "در انتظار صف",
    "ARMED_ON_QUEUE": "مسلح روی صف",
    "FIRED": "شلیک‌شده",
    "DISARMED": "غیرمسلح",
    "STALE": "داده کهنه",
    "Delete watch '{symbol}'?": "آیا دیده‌بان نماد «{symbol}» حذف شود؟",
    "Arm Watch Confirmation": "تأیید فعال‌کردن دیده‌بان",
    "Stop Watcher?": "آیا دیده‌بان متوقف شود؟",
    "Active trade watches are armed. Stop watcher anyway?": "دیده‌بان‌های معاملاتی فعال و مسلح هستند. آیا دیده‌بان متوقف شود؟",
    "Close Confirmation": "تایید خروج از برنامه",

    # Watch Edit Dialog
    "Add Queue Watch": "افزودن دیده‌بان صف",
    "Edit Queue Watch": "ویرایش دیده‌بان صف",
    "Symbol:": "نماد:",
    "Lookup": "استعلام",
    "Name:": "نام شرکت:",
    "ISIN:": "شناسه ISIN:",
    "TSETMC insCode:": "کد TSETMC:",
    "Queue Side:": "سمت صف:",
    "Action:": "نوع عملیات:",
    "alarm": "هشدار صوتی (Alarm)",
    "sell": "فروش خودکار (Sell)",
    "buy": "خرید خودکار (Buy)",
    "Drop from Peak (%):": "درصد افت از اوج (%):",
    "Drop Rate (%):": "نرخ افت ناگهانی (%):",
    "Confirm Polls:": "گام‌های تایید متوالی:",
    "Size Mode:": "حالت تعیین حجم:",
    "shares": "تعداد سهم (Shares)",
    "percent": "درصد دارایی (Percent)",
    "Size Value:": "مقدار حجم:",
    "Holding (shares):": "کل دارایی (تعداد سهم):",
    "Max Order (0=broker):": "سقف هر سفارش (۰ = کارگزاری):",
    "Account #:": "شماره حساب:",
    "Cancel": "انصراف",
    "Symbol must not be empty.": "نماد نمی‌تواند خالی باشد.",
    "Lookup failed: symbol not found.": "استعلام ناموفق: نماد یافت نشد.",
    "Please resolve the symbol first.": "لطفاً ابتدا نماد را استعلام و تایید کنید.",
}


class I18nManager(QObject):
    """Singleton manager for application language and translation events."""

    _instance: "I18nManager | None" = None
    language_changed = pyqtSignal(str)

    def __init__(self, default_lang: str = "en"):
        super().__init__()
        self._current_lang = default_lang

    @classmethod
    def instance(cls) -> "I18nManager":
        if cls._instance is None:
            cls._instance = I18nManager()
        return cls._instance

    @property
    def current_language(self) -> str:
        return self._current_lang

    def set_language(self, lang: str) -> None:
        if lang not in ("en", "fa"):
            lang = "en"
        if self._current_lang != lang:
            self._current_lang = lang
            self.language_changed.emit(lang)

    def translate(self, text: str, default: str | None = None) -> str:
        if self._current_lang == "fa":
            return FA_TRANSLATIONS.get(text, default if default is not None else text)
        return text


def get_language() -> str:
    return I18nManager.instance().current_language


def set_language(lang: str) -> None:
    I18nManager.instance().set_language(lang)


def tr(text: str, default: str | None = None) -> str:
    """Translate string according to current language."""
    return I18nManager.instance().translate(text, default)
