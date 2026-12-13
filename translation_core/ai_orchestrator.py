"""Offline-capable AI Orchestrator with routing tiers, token budget, and RTL detection."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Literal

RoutingTier = Literal["fast", "high_accuracy"]
RTL_LANGUAGES = frozenset({"ar", "he", "ur"})

_PLACEHOLDER_RE = re.compile(r"\{\{(?:PII|GLOSS)_\d+\}\}")

# Built-in deterministic enterprise UI dictionary for offline translation.
_ENTERPRISE_DICT: dict[str, dict[str, str]] = {
    "es": {
        "view document": "Ver Documento",
        "save": "Guardar",
        "cancel": "Cancelar",
        "submit": "Enviar",
        "dashboard": "Panel de Control",
        "settings": "Configuración",
        "delete": "Eliminar",
        "approve": "Aprobar",
        "search": "Buscar",
        "user profile": "Perfil de Usuario",
        "invoice": "Factura",
        "employee name": "Nombre del Empleado",
        "login": "Iniciar Sesión",
        "logout": "Cerrar Sesión",
        "edit": "Editar",
        "create": "Crear",
        "close": "Cerrar",
        "next": "Siguiente",
        "previous": "Anterior",
        "confirm": "Confirmar",
        "reject": "Rechazar",
        "export": "Exportar",
        "import": "Importar",
        "download": "Descargar",
        "upload": "Subir",
        "print": "Imprimir",
        "help": "Ayuda",
        "notifications": "Notificaciones",
        "reports": "Informes",
        "analytics": "Analítica",
        "status": "Estado",
        "actions": "Acciones",
        "total": "Total",
        "amount": "Monto",
        "date": "Fecha",
        "description": "Descripción",
        "welcome": "Bienvenido",
        "home": "Inicio",
        "profile": "Perfil",
        "password": "Contraseña",
        "email": "Correo Electrónico",
        "phone": "Teléfono",
    },
    "hi": {
        "view document": "दस्तावेज़ देखें",
        "save": "सहेजें",
        "cancel": "रद्द करें",
        "submit": "जमा करें",
        "dashboard": "डैशबोर्ड",
        "settings": "सेटिंग्स",
        "delete": "हटाएं",
        "approve": "स्वीकृत करें",
        "search": "खोजें",
        "user profile": "उपयोगकर्ता प्रोफ़ाइल",
        "invoice": "चालान",
        "employee name": "कर्मचारी का नाम",
        "login": "लॉग इन करें",
        "logout": "लॉग आउट करें",
        "edit": "संपादित करें",
        "create": "बनाएं",
        "close": "बंद करें",
        "next": "अगला",
        "previous": "पिछला",
        "confirm": "पुष्टि करें",
        "reject": "अस्वीकार करें",
        "export": "निर्यात करें",
        "import": "आयात करें",
        "download": "डाउनलोड करें",
        "upload": "अपलोड करें",
        "print": "प्रिंट करें",
        "help": "सहायता",
        "notifications": "सूचनाएं",
        "reports": "रिपोर्ट",
        "analytics": "विश्लेषण",
        "status": "स्थिति",
        "actions": "कार्रवाई",
        "total": "कुल",
        "amount": "राशि",
        "date": "तिथि",
        "description": "विवरण",
        "welcome": "स्वागत है",
        "home": "होम",
        "profile": "प्रोफ़ाइल",
        "password": "पासवर्ड",
        "email": "ईमेल",
        "phone": "फ़ोन",
    },
    "ar": {
        "view document": "عرض المستند",
        "save": "حفظ",
        "cancel": "إلغاء",
        "submit": "إرسال",
        "dashboard": "لوحة التحكم",
        "settings": "الإعدادات",
        "delete": "حذف",
        "approve": "موافقة",
        "search": "بحث",
        "user profile": "ملف المستخدم",
        "invoice": "فاتورة",
        "employee name": "اسم الموظف",
        "login": "تسجيل الدخول",
        "logout": "تسجيل الخروج",
        "edit": "تعديل",
        "create": "إنشاء",
        "close": "إغلاق",
        "next": "التالي",
        "previous": "السابق",
        "confirm": "تأكيد",
        "reject": "رفض",
        "export": "تصدير",
        "import": "استيراد",
        "download": "تنزيل",
        "upload": "رفع",
        "print": "طباعة",
        "help": "مساعدة",
        "notifications": "الإشعارات",
        "reports": "التقارير",
        "analytics": "التحليلات",
        "status": "الحالة",
        "actions": "الإجراءات",
        "total": "الإجمالي",
        "amount": "المبلغ",
        "date": "التاريخ",
        "description": "الوصف",
        "welcome": "مرحباً",
        "home": "الرئيسية",
        "profile": "الملف الشخصي",
        "password": "كلمة المرور",
        "email": "البريد الإلكتروني",
        "phone": "الهاتف",
    },
    "de": {
        "view document": "Dokument anzeigen",
        "save": "Speichern",
        "cancel": "Abbrechen",
        "submit": "Absenden",
        "dashboard": "Dashboard",
        "settings": "Einstellungen",
        "delete": "Löschen",
        "approve": "Genehmigen",
        "search": "Suchen",
        "user profile": "Benutzerprofil",
        "invoice": "Rechnung",
        "employee name": "Mitarbeitername",
        "login": "Anmelden",
        "logout": "Abmelden",
        "edit": "Bearbeiten",
        "create": "Erstellen",
        "close": "Schließen",
        "next": "Weiter",
        "previous": "Zurück",
        "confirm": "Bestätigen",
        "reject": "Ablehnen",
        "export": "Exportieren",
        "import": "Importieren",
        "download": "Herunterladen",
        "upload": "Hochladen",
        "print": "Drucken",
        "help": "Hilfe",
        "notifications": "Benachrichtigungen",
        "reports": "Berichte",
        "analytics": "Analytik",
        "status": "Status",
        "actions": "Aktionen",
        "total": "Gesamt",
        "amount": "Betrag",
        "date": "Datum",
        "description": "Beschreibung",
        "welcome": "Willkommen",
        "home": "Startseite",
        "profile": "Profil",
        "password": "Passwort",
        "email": "E-Mail",
        "phone": "Telefon",
    },
    "fr": {
        "view document": "Voir le Document",
        "save": "Enregistrer",
        "cancel": "Annuler",
        "submit": "Soumettre",
        "dashboard": "Tableau de Bord",
        "settings": "Paramètres",
        "delete": "Supprimer",
        "approve": "Approuver",
        "search": "Rechercher",
        "user profile": "Profil Utilisateur",
        "invoice": "Facture",
        "employee name": "Nom de l'Employé",
        "login": "Connexion",
        "logout": "Déconnexion",
        "edit": "Modifier",
        "create": "Créer",
        "close": "Fermer",
        "next": "Suivant",
        "previous": "Précédent",
        "confirm": "Confirmer",
        "reject": "Rejeter",
        "export": "Exporter",
        "import": "Importer",
        "download": "Télécharger",
        "upload": "Téléverser",
        "print": "Imprimer",
        "help": "Aide",
        "notifications": "Notifications",
        "reports": "Rapports",
        "analytics": "Analytique",
        "status": "Statut",
        "actions": "Actions",
        "total": "Total",
        "amount": "Montant",
        "date": "Date",
        "description": "Description",
        "welcome": "Bienvenue",
        "home": "Accueil",
        "profile": "Profil",
        "password": "Mot de Passe",
        "email": "E-mail",
        "phone": "Téléphone",
    },
    "zh-cn": {
        "view document": "查看文档",
        "save": "保存",
        "cancel": "取消",
        "submit": "提交",
        "dashboard": "仪表盘",
        "settings": "设置",
        "delete": "删除",
        "approve": "批准",
        "search": "搜索",
        "user profile": "用户资料",
        "invoice": "发票",
        "employee name": "员工姓名",
        "purchase order": "采购订单",
        "login": "登录",
        "logout": "退出登录",
        "edit": "编辑",
        "create": "新建",
        "close": "关闭",
        "next": "下一步",
        "previous": "上一步",
        "confirm": "确认",
        "reject": "拒绝",
        "export": "导出",
        "import": "导入",
        "download": "下载",
        "upload": "上传",
        "print": "打印",
        "help": "帮助",
        "notifications": "通知",
        "reports": "报表",
        "analytics": "分析",
        "status": "状态",
        "actions": "操作",
        "total": "总计",
        "amount": "金额",
        "date": "日期",
        "description": "描述",
        "welcome": "欢迎",
        "home": "首页",
        "profile": "个人资料",
        "password": "密码",
        "email": "电子邮件",
        "phone": "电话",
        "order": "订单",
        "check": "检查",
        "run": "运行",
        "overview": "概览",
        "attendance": "考勤",
        "workforce": "员工队伍",
        "leave": "请假",
        "authorization": "权限管理",
        "organization": "组织架构",
        "recruitment": "招聘",
        "documents": "文档",
        "quick navigation": "快速导航",
        "account": "账户",
        "active": "已启用",
        "disabled": "已禁用",
        "not set": "未设置",
        "production": "生产环境",
        "recent sessions": "最近会话",
        "sessions": "会话",
        "active sessions": "活跃会话",
        "account status": "账户状态",
        "ip address": "IP 地址",
        "device": "设备",
        "last activity": "最近活动",
        "view all": "查看全部",
        "good afternoon": "下午好",
        "good morning": "早上好",
        "my workspace": "我的工作区",
        "action center": "操作中心",
        "employee directory": "员工名录",
        "roles & permissions": "角色与权限",
        "shifts & punches": "班次与打卡",
        "apply & approve": "申请与审批",
        "records & vault": "记录与档案库",
        "workforce insights": "人力洞察",
        "hierarchy & structure": "组织层级与架构",
        "manage sessions": "管理会话",
        "my workspace (ess)": "我的工作区 (ESS)",
        "my punches & clock": "我的打卡记录",
        "ot request & approval": "加班申请与审批",
        "my leave balances": "我的请假余额",
        "apply for leave": "申请请假",
        "attendance regularization": "考勤补签",
        "my requests": "我的请求",
        "service center hub": "服务中心",
        "helpdesk & requests": "服务台与请求",
        "knowledge base": "知识库",
        "document center": "文档中心",
        "recognition & kudos": "表彰与赞赏",
        "engagement & pulse": "敬业度与脉搏",
        "request": "请求",
        "requests": "请求",
        "my": "我的",
        "offroll": "外包",
        "regularization": "补签",
    },
    "zh-tw": {
        "view document": "查看文件",
        "save": "儲存",
        "cancel": "取消",
        "submit": "送出",
        "dashboard": "儀表板",
        "settings": "設定",
        "delete": "刪除",
        "approve": "核准",
        "search": "搜尋",
        "user profile": "使用者資料",
        "invoice": "發票",
        "employee name": "員工姓名",
        "purchase order": "採購訂單",
        "login": "登入",
        "logout": "登出",
        "edit": "編輯",
        "create": "建立",
        "close": "關閉",
        "next": "下一步",
        "previous": "上一步",
        "confirm": "確認",
        "reject": "拒絕",
        "export": "匯出",
        "import": "匯入",
        "download": "下載",
        "upload": "上傳",
        "print": "列印",
        "help": "說明",
        "notifications": "通知",
        "reports": "報表",
        "analytics": "分析",
        "status": "狀態",
        "actions": "操作",
        "total": "總計",
        "amount": "金額",
        "date": "日期",
        "description": "描述",
        "welcome": "歡迎",
        "home": "首頁",
        "profile": "個人資料",
        "password": "密碼",
        "email": "電子郵件",
        "phone": "電話",
        "order": "訂單",
        "check": "檢查",
        "run": "執行",
    },
}

_ROLE_AWARE_TERMS: dict[str, dict[str, dict[str, str]]] = {
    "zh-cn": {
        "order": {"button": "下单", "table_header": "订单", "menu": "订单管理"},
        "check": {"button": "检查", "table_header": "核对", "menu": "支票"},
        "run": {"button": "运行", "table_header": "批次", "menu": "运行任务"},
    },
    "zh-tw": {
        "order": {"button": "下單", "table_header": "訂單", "menu": "訂單管理"},
        "check": {"button": "檢查", "table_header": "核對", "menu": "支票"},
        "run": {"button": "執行", "table_header": "批次", "menu": "執行任務"},
    },
}


@dataclass(frozen=True)
class AITranslationResult:
    translated_text: str
    direction: Literal["LTR", "RTL"]
    routing_tier: RoutingTier
    tokens_used: int


class AIOrchestrator:
    """Offline-first AI translation orchestrator with routing tiers and token budget tracking."""

    def __init__(
        self,
        routing_tier: RoutingTier = "fast",
        max_token_budget: int = 1_000_000,
    ) -> None:
        self.routing_tier: RoutingTier = routing_tier
        self.max_token_budget: int = max_token_budget
        self.tokens_used: int = 0
        self.calls_count: int = 0

    @property
    def remaining_budget(self) -> int:
        return max(0, self.max_token_budget - self.tokens_used)

    @staticmethod
    def get_direction(target_lang: str) -> Literal["LTR", "RTL"]:
        base_lang = target_lang.strip().lower().split("-")[0]
        return "RTL" if base_lang in RTL_LANGUAGES else "LTR"

    def translate(
        self,
        text: str,
        target_lang: str,
        source_lang: str = "en",
        routing_tier: RoutingTier | None = None,
        element_role: str = "generic",
    ) -> AITranslationResult:
        """Translate ``text`` into ``target_lang`` using built-in dictionary or offline fallback."""
        tier = routing_tier or self.routing_tier
        direction = self.get_direction(target_lang)

        if not text or not text.strip():
            return AITranslationResult(
                translated_text=text,
                direction=direction,
                routing_tier=tier,
                tokens_used=0,
            )

        estimated_tokens = self._estimate_tokens(text, tier)
        if self.tokens_used + estimated_tokens > self.max_token_budget:
            raise RuntimeError(
                f"AI token budget exceeded ({self.tokens_used}/{self.max_token_budget})."
            )

        self.tokens_used += estimated_tokens
        self.calls_count += 1

        norm_target = target_lang.strip().lower().replace("_", "-")
        if norm_target.startswith("zh"):
            if any(tag in norm_target for tag in ("tw", "hk", "mo", "hant")):
                lang_key = "zh-tw"
            else:
                lang_key = "zh-cn"
        else:
            lang_key = norm_target.split("-")[0]

        if lang_key == source_lang.strip().lower().split("-")[0]:
            return AITranslationResult(
                translated_text=text,
                direction=direction,
                routing_tier=tier,
                tokens_used=estimated_tokens,
            )

        translated = self._translate_offline(text, lang_key, element_role=element_role)
        if translated.startswith(f"[{lang_key}] "):
            llm_translated = self._translate_via_llm(
                text, source_lang=source_lang, target_lang=target_lang, element_role=element_role
            )
            if llm_translated:
                translated = llm_translated
        return AITranslationResult(
            translated_text=translated,
            direction=direction,
            routing_tier=tier,
            tokens_used=estimated_tokens,
        )

    @staticmethod
    def _translate_via_llm(
        text: str, source_lang: str, target_lang: str, element_role: str = "generic"
    ) -> str | None:
        """Use Gemini or Groq REST API for fluent out-of-vocabulary translation when key is set."""
        gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
        groq_key = os.environ.get("GROQ_API_KEY", "").strip()
        if not gemini_key and not groq_key:
            return None

        prompt = (
            f"Translate this UI {element_role} text from {source_lang} to {target_lang}. "
            "Preserve any {{PII_n}} or {{GLOSS_n}} placeholders verbatim. "
            "Return ONLY the translated string with no quotes or explanation:\n"
            f"{text}"
        )
        try:
            import httpx

            if gemini_key:
                resp = httpx.post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={gemini_key}",
                    json={"contents": [{"parts": [{"text": prompt}]}]},
                    timeout=8.0,
                )
                if resp.status_code == 200:
                    data = resp.json()
                    cand = data["candidates"][0]["content"]["parts"][0]["text"].strip()
                    if cand:
                        return cand
            if groq_key:
                resp = httpx.post(
                    "https://api.groq.com/openai/v1/chat/completions",
                    headers={"Authorization": f"Bearer {groq_key}"},
                    json={
                        "model": "llama-3.1-8b-instant",
                        "messages": [{"role": "user", "content": prompt}],
                        "temperature": 0.1,
                    },
                    timeout=8.0,
                )
                if resp.status_code == 200:
                    cand = resp.json()["choices"][0]["message"]["content"].strip()
                    if cand:
                        return cand
        except Exception:
            return None
        return None

    def _translate_offline(self, text: str, lang_key: str, element_role: str = "generic") -> str:
        lang_dict = _ENTERPRISE_DICT.get(lang_key)
        stripped = text.strip()
        norm = " ".join(stripped.lower().split())

        role_map = _ROLE_AWARE_TERMS.get(lang_key, {}).get(norm)
        if role_map and element_role in role_map:
            return role_map[element_role]

        if lang_dict:
            # 1. Exact phrase match
            if norm in lang_dict:
                return lang_dict[norm]

            # 2. If text contains placeholders (e.g. "Employee Name: {{PII_0}}"),
            # translate known dictionary terms around placeholders.
            if _PLACEHOLDER_RE.search(stripped):
                candidate = stripped
                replaced_any = False
                for src_phrase in sorted(lang_dict, key=len, reverse=True):
                    pattern = re.compile(rf"\b{re.escape(src_phrase)}\b", re.IGNORECASE)
                    if pattern.search(candidate):
                        candidate = pattern.sub(lang_dict[src_phrase], candidate)
                        replaced_any = True
                if replaced_any:
                    return candidate

        # 3. If the entire string is just a placeholder, return as-is.
        if _PLACEHOLDER_RE.fullmatch(stripped):
            return text

        return f"[{lang_key}] {text}"

    @staticmethod
    def _estimate_tokens(text: str, tier: RoutingTier) -> int:
        base = max(4, len(text.split()) * 2 + len(text) // 4)
        return base * 2 if tier == "high_accuracy" else base

    def reset_budget(self) -> None:
        self.tokens_used = 0
        self.calls_count = 0

    def get_usage(self) -> dict[str, int | str]:
        return {
            "routing_tier": self.routing_tier,
            "tokens_used": self.tokens_used,
            "max_token_budget": self.max_token_budget,
            "remaining_budget": self.remaining_budget,
            "calls_count": self.calls_count,
        }
