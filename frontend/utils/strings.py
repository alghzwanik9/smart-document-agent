"""Every piece of interface text, so the language is changed here and nowhere else."""

APP_TITLE = "HR Analysis — تحليل الموارد البشرية"
APP_CAPTION = "ارفع كشوف الرواتب (PDF وWord وExcel وCSV) ليستخرج النظام بياناتها ويعرضها للمراجعة."

UPLOAD_HEADER = "رفع المستندات"
UPLOAD_LABEL = "اسحب الملفات هنا أو اخترها من جهازك"
UPLOAD_HELP = "الأنواع المقبولة: PDF وDOCX وXLSX وCSV، وبحد أقصى {max_mb} ميغابايت للملف."
UPLOAD_BUTTON = "ابدأ الرفع والمعالجة"
UPLOAD_NONE = "اختر ملفاً واحداً على الأقل."
UPLOAD_OK = "تم رفع «{name}» وبدأت معالجته."
UPLOAD_FAILED = "تعذّر رفع «{name}»: {reason}"
UPLOAD_DUPLICATE = "«{name}» مرفوع سابقاً كمستند #{document_id}، فلم يُحفظ منه نسخة ثانية."
INTAKE_NID_FROM_DOCUMENT = "الهوية الوطنية مستخرجة من المستند ومحفوظة مشفّرة فقط؛ تُستعمل في المطابقة تلقائياً، ولا تُعرض. اكتب هوية في الخانة لتحلّ محلها."

LIST_HEADER = "المستندات"
LIST_EMPTY = "لا توجد مستندات بعد. ارفع أول كشف رواتب."
COLUMN_FILE = "الملف"
COLUMN_TYPE = "النوع"
COLUMN_STATUS = "الحالة"
COLUMN_UPLOADED = "تاريخ الرفع"
COLUMN_ACTIONS = "إجراءات"

STATUS_LABELS = {
    "pending": "بانتظار المعالجة",
    "processing": "قيد المعالجة",
    "completed": "اكتملت المعالجة",
    "failed": "فشلت المعالجة",
}
STATUS_COLORS = {"pending": "gray", "processing": "blue", "completed": "green", "failed": "red"}

DELETE = "حذف"
DELETE_NOTE = "يُحذف المستند مع ملفه الأصلي وكل حقوله المستخرجة، ولا يمكن التراجع."
DELETE_CONFIRM = "تأكيد الحذف"
DELETE_DONE = "حُذف «{name}»."
DELETE_FAILED = "تعذّر حذف «{name}»: {reason}"

NAV_HOME = "المستندات"
NAV_DETAILS = "تفاصيل المستند"
NAV_ANALYTICS = "التحليلات"
DETAILS_BUTTON = "التفاصيل"

DETAILS_NO_ID = "لم يُحدد مستند. افتح مستنداً من قائمة المستندات."
DETAILS_NOT_FOUND = "المستند غير موجود. ربما حُذف."
DETAILS_NOT_READY = "لم تكتمل معالجة هذا المستند بعد. الحالة: {status}."
DETAILS_INFO = "{type} - {size} - رُفع في {when}"

FIELDS_HEADER = "الحقول المستخرجة"
FIELDS_HELP = "عدّل أي قيمة في عمود «القيمة» ثم اضغط حفظ التعديلات. الحقول التي لم تُوجد في المستند أو لا تتسق حساباتها تُعلَّم بأنها تحتاج مراجعة."
FIELDS_EMPTY = "لا توجد حقول مستخرجة لهذا المستند."
FILTER_REVIEW = "الحقول التي تحتاج مراجعة فقط"
FILTER_REVIEW_EMPTY = "لا توجد حقول تحتاج مراجعة."
COLUMN_RECORD = "الموظف"
COLUMN_FIELD = "الحقل"
COLUMN_ORIGINAL = "المستخرج"
COLUMN_VALUE = "القيمة"
COLUMN_CONFIDENCE = "الثقة"
COLUMN_NOTE = "ملاحظة"
NOTE_REVIEW = "تحتاج مراجعة"
NOTE_CORRECTED = "مصحَّحة"
RECORD_FALLBACK = "سجل {number}"
FIELD_LABELS = {
    "employee_name": "اسم الموظف",
    "employee_id": "الرقم الوظيفي",
    "period": "الفترة",
    "basic_salary": "الراتب الأساسي",
    "allowances": "البدلات",
    "deductions": "الاستقطاعات",
    "net_salary": "صافي الراتب",
    "currency": "العملة",
}
SAVE = "حفظ التعديلات"
SAVE_NONE = "لا توجد تعديلات للحفظ."
SAVE_DONE = "حُفظ {count} تعديل."
SAVE_FAILED = "تعذّر حفظ «{field}» للموظف «{record}»: {reason}"

KPI_RECORDS = "عدد الموظفين"
KPI_TOTAL_NET = "مجموع صافي الرواتب"
KPI_CONFIDENCE = "متوسط الثقة"
KPI_REVIEW = "حقول تحتاج مراجعة"
CHARTS_HEADER = "الرسوم البيانية"
CHART_COMPONENTS = "مكونات الراتب لكل موظف"
CHART_LIMIT = "يعرض الرسم أول {count} موظفاً من {total}."
CHART_EMPTY = "لا أرقام كافية لرسم بياني."
CHART_SERIES = {"basic_salary": "الراتب الأساسي", "allowances": "البدلات", "deductions": "الاستقطاعات"}

EXPORT_HEADER = "التصدير"
EXPORT_NOTE = "يُنشأ ملف جديد بصيغة الأصل ({format}) وبالقيم المصححة، ويبقى الملف الأصلي كما هو."
EXPORT_PDF_NOTE = "تصدير PDF بأفضل جهد: تُستبدل القيم في مواضعها، وقد يصغر الخط ليناسب المساحة."
EXPORT_PREPARE = "تجهيز ملف {format}"
EXPORT_DOWNLOAD = "تنزيل الملف"
EXPORT_READY = "الملف جاهز للتنزيل."
EXPORT_UNPLACED = "لم يُعثر على موضع {count} تصحيحاً في الملف فلم يُطبَّق: {fields}. عدّلها في الملف المصدَّر يدوياً."
EXPORT_FAILED = "تعذّر التصدير: {reason}"

PAGE_PREVIOUS = "السابق"
PAGE_NEXT = "التالي"
PAGE_OF = "صفحة {page} من {pages}"
TOTAL = "{total} مستند"

ERROR_NO_KEY = "لم يُضبط مفتاح الوصول. عيّن المتغير API_KEY في بيئة الواجهة (انظر .env.example)."
ERROR_UNREACHABLE = "تعذّر الاتصال بالخدمة الخلفية على {url}. تأكد من تشغيلها."
ERROR_REJECTED_KEY = "رفضت الخدمة الخلفية مفتاح الوصول. تأكد أن API_KEY متطابق في الخدمتين."
ERROR_GENERIC = "خطأ من الخدمة الخلفية ({status}): {reason}"

ANALYTICS_TITLE = "التحليلات العامة"
ANALYTICS_CAPTION = "ملخص عبر كل المستندات، وما تعلّمه النظام من تصحيحاتك."
ANALYTICS_EMPTY = "لا توجد مستندات بعد، فلا ملخص يُعرض. ارفع أول كشف رواتب."
KPI_DOCUMENTS = "عدد المستندات"
KPI_COMPLETED = "مستندات اكتملت معالجتها"
KPI_FIELDS = "عدد الحقول المستخرجة"
KPI_CORRECTIONS = "عدد التصحيحات"
KPI_NO_CONFIDENCE = "-"
CHART_BY_TYPE = "المستندات حسب النوع"
CHART_BY_STATUS = "المستندات حسب الحالة"
CHART_BY_FIELD = "التصحيحات حسب الحقل"
CHART_CONFIDENCE = "متوسط الثقة في كل الحقول"
CORRECTIONS_HEADER = "آخر التصحيحات"
CORRECTIONS_HELP = "كل تصحيح يُحفظ مثالاً، وتُعرض الأقرب منها على النموذج عند معالجة المستندات التالية."
CORRECTIONS_EMPTY = "لم تُصحَّح أي قيمة بعد."
COLUMN_BEFORE = "المستخرج"
COLUMN_AFTER = "بعد التصحيح"
COLUMN_DATE = "تاريخ التصحيح"
COLUMN_DOCUMENT = "المستند"

# ---------------------------------------------------------------------- YMG governance & intake
YAHYA_TITLE = "نظام YMG"
YAHYA_CAPTION = "بوابة حوكمة وقيد المعاملات، الفرز الذكي والتحقق من سوابق القضايا، والتتبع الهرمي لسجل الموظف."
TAB_INTAKE = "تقييم وقيد المعاملات"
TAB_QUEUE = "طابور المراجعة البشرية"
TAB_SLA = "تنبيهات المهل النظامية"
TAB_SEARCH = "البحث الهرمي وسجل المعاملات"
TAB_EXPORT = "تصدير المزامنة والتدقيق"

DECISION_LABELS = {
    "NO_MATCH": "معاملة جديدة كلياً (آمنة للقيد الفوري)",
    "SIMILAR_FOUND": "تم العثور على معاملات مشابهة (يتطلب مراجعة مسؤول الموارد البشرية)",
    "SAME_PERSON_NEW_TOPIC": "موظف مسجل مسبقاً بموضوع أو دعوى مستقلة (قيد معاملة جديدة لنفس الموظف)",
}
PRIORITY_LABELS = {
    "P1": "أولوية قصوى P1 (مهلة نظامية 5 أيام عمل أو أقل)",
    "P2": "أولوية عادية P2",
    "P3": "أولوية منخفضة P3",
}
CASE_STATUS_LABELS = {
    "NEW": "جديدة",
    "ANL": "قيد الدراسة والتحليل",
    "WAI": "بانتظار الإفادة",
    "RDY": "جاهزة للقرار",
    "CLS": "مغلقة",
    "HLD": "معلقة",
}


# ---------------------------------------------------------------------- human review & draft approval
REVIEW_TITLE = "مراجعة بشرية مطلوبة"
REVIEW_CAPTION = "المسودة اقتراح من النظام فقط. لا يُسجَّل شيء في السجل إلا بعد اعتمادك أنت."
REVIEW_NO_POLICY = "لا يوجد قرار سياسة محفوظ لهذا المستند، فيُراجَع بشرياً."
REVIEW_SLA_REASON = "تنبيه مهلة نظامية بأولوية قصوى (P1)"
REVIEW_POLICY_VERSION = "نسخة السياسة: {version}"
REVIEW_REASONS_HEADER = "أسباب التحويل للمراجعة"
POLICY_REASON_LABELS = {
    "decision:SIMILAR_FOUND": "توجد معاملات مشابهة",
    "decision:SAME_PERSON_NEW_TOPIC": "موظف مسجل مسبقاً بموضوع جديد",
    "priority:P1": "أولوية قصوى (P1)",
    "domain:LEG": "نطاق قانوني: يُراجَع دائماً",
    "domain:AUD": "نطاق رقابي: يُراجَع دائماً",
    "amount:over_limit": "المبلغ يتجاوز حد القيد الآلي",
    "confidence:below_threshold": "ثقة الاستخراج دون العتبة أو غير معروفة",
    "ocr:below_threshold": "ثقة قراءة المسح الضوئي دون العتبة",
    "ocr:vlm_reread": "أُعيدت قراءة صفحة بنموذج الرؤية (لم تُعاير بعد)",
    "policy:missing": "لا قرار سياسة محفوظ",
}
POLICY_REASON_PREFIX_LABELS = {
    "payroll_warnings": "تحذيرات جودة في بيانات الرواتب ({value})",
    "domain:unsupported": "نطاق غير مدعوم ({value})",
}
REVIEW_GENERATE = "توليد مسودة"
REVIEW_REFRESH = "تحديث المسودة"
REVIEW_WAITING = "يجري توليد المسودة..."
REVIEW_NO_DRAFT = "ولّد المسودة أولاً لتظهر خيارات الاعتماد."
REVIEW_DRAFT_FAILED = "تعذّر توليد المسودة: {reason}"
REVIEW_BRIEF = "ملخص المراجعة"
REVIEW_REPLY = "مسودة الرد (قابلة للتعديل قبل الإرسال)"
REVIEW_REPLY_NOT_SAVED = "نص الرد لا يُحفظ في السجل؛ انسخه بعد التعديل وأرسله بالوسيلة المعتمدة."
REVIEW_ACTION = "الإجراء المقترح"
REVIEW_CITED = "سوابق مغلقة مستشهد بها"
REVIEW_CITED_NOTE = "تحقق النظام من أن كل معاملة هنا من السوابق المغلقة المسترجعة لهذا الطلب."
REVIEW_NO_CITED = "لا توجد سوابق مغلقة مطابقة في هذا النطاق."
REVIEW_DRAFT_FOR_DOCUMENT = "المسودة لمستند #{document_id}"
ACTION_LABELS = {
    "link_existing": "ربط بمعاملة قائمة",
    "open_new_case": "قيد معاملة جديدة",
    "request_correction": "طلب تصحيح أو استكمال",
}
APPROVE_HEADER = "اعتماد بشري"
APPROVE_LINK = "اعتماد وربط بمعاملة قائمة"
APPROVE_NEW = "اعتماد وقيد معاملة جديدة"
APPROVE_CORRECTION = "طلب تصحيح"
APPROVE_TARGET = "المعاملة التي يُسجَّل عليها الإجراء"
APPROVE_PRECEDENT = "السابقة المراد الربط بها"
APPROVE_NOTE = "ملاحظة المراجع (اختيارية)"
APPROVE_NO_TARGET = "لا توجد معاملة قائمة يُسجَّل عليها هذا الإجراء. صحّح الحقول وأعد التقييم."
APPROVE_NO_TARGET_CORRECTION = "لا توجد بيانات استقبال لفتح معاملة بانتظار التصحيح. صحّح الحقول وأعد التقييم."
APPROVE_NO_PRECEDENT = "لا توجد سابقة مغلقة للربط بها."
APPROVE_SAVED_EVENT = "سُجِّل الحدث {ev_id} على المعاملة {case_id} باسم المراجع (بشري)."
APPROVE_SAVED_CASE = "قُيِّدت المعاملة {case_id} تحت ملف الموظف {per_id} باسم المراجع (بشري)."
APPROVE_SAVED_WAITING = "فُتحت المعاملة {case_id} بحالة «بانتظار الإفادة» تحت ملف الموظف {per_id} باسم المراجع (بشري)."
APPROVE_FAILED = "تعذّر الاعتماد: {reason}"
EVENT_DESC_LINK = "اعتماد بشري: ربط بمعاملة قائمة بعد المراجعة"
EVENT_DESC_NEW = "اعتماد بشري: قيد معاملة جديدة بعد المراجعة"
EVENT_DESC_CORRECTION = "اعتماد بشري: طلب تصحيح أو استكمال البيانات"
EVENT_DESC_CORRECTION_NEW = "اعتماد بشري: فتح معاملة بانتظار التصحيح أو استكمال البيانات"
EVENT_REASON = "الإجراء المقترح: {action}"
EVENT_REASON_CITED = "السوابق: {cited}"
EVENT_REASON_TARGET = "المربوطة بـ: {target}"
EVENT_REASON_NOTE = "ملاحظة: {note}"
EVENT_REASON_JOIN = " | "

QUEUE_TITLE = "طابور المراجعة البشرية"
QUEUE_CAPTION = "المستندات التي حوّلتها السياسة إلى مراجع بشري ولم يُتخذ عليها إجراء بعد، سواء رُفعت يدوياً أو عبر الاستقبال الآلي. الأقدم أولاً."
QUEUE_EMPTY = "لا توجد مستندات بانتظار المراجعة."
SEARCH_NATIONAL_ID_WARNING = "يبدو أن النص المدخل رقم هوية وطنية. لا يُرسل رقم الهوية في البحث لأن عنوان الطلب يُسجَّل؛ ابحث بالاسم أو الرقم الوظيفي أو رقم المعاملة أو رقم المرجع."
QUEUE_COUNT_LABEL = "بانتظار المراجعة"
QUEUE_FAILED = "تعذّر جلب طابور المراجعة: {reason}"
QUEUE_PICK = "اختر المستند للمراجعة"
QUEUE_ITEM = "مستند #{document_id} — {subject} ({filename})"
QUEUE_NO_SUBJECT = "بلا موضوع"
QUEUE_DRAFT_FAILED = "تعذّر جلب مسودة المستند: {reason}"
QUEUE_NO_DRAFT = "لا توجد مسودة استقبال محفوظة لهذا المستند."
QUEUE_HANDLED = "تمت معالجة المستند #{document_id}: {result}"
QUEUE_REVIEW_FLAG = "إعادة قراءة بالرؤية الحاسوبية"
QUEUE_COLUMNS = {
    "document": "المستند", "subject": "الموضوع", "person": "صاحب المعاملة", "domain": "النطاق",
    "confidence": "ثقة الاستخراج", "reasons": "أسباب التحويل", "action": "الإجراء المقترح", "date": "تاريخ الرفع",
}

CLOSE_REASON_LABEL = "سبب الإغلاق"
CLOSE_REASON_PLACEHOLDER = "كيف انتهت المعاملة؟ يصير هذا النص سابقة تُستشهد بها المسودات لاحقاً."
CLOSE_BUTTON = "إغلاق القضية"
CLOSE_REASON_REQUIRED = "اكتب سبب الإغلاق أولاً."
CLOSE_DONE = "أُغلقت المعاملة {case_id} وسُجِّل الحدث {ev_id} باسم المراجع (بشري)."
CLOSE_FAILED = "تعذّر إغلاق المعاملة: {reason}"
CLOSE_NOTE = "يمكن إعادة فتح المعاملة المغلقة لاحقاً مع ذكر السبب، وتخرج حينها من السوابق."

REOPEN_REASON_LABEL = "سبب إعادة الفتح"
REOPEN_REASON_PLACEHOLDER = "لماذا تُفتح المعاملة من جديد؟ يُسجَّل السبب في سجل الأحداث."
REOPEN_BUTTON = "إعادة فتح القضية"
REOPEN_REASON_REQUIRED = "اكتب سبب إعادة الفتح أولاً."
REOPEN_DONE = "أُعيد فتح المعاملة {case_id} وسُجِّل الحدث {ev_id} باسم المراجع (بشري)، وخرجت من السوابق."
REOPEN_FAILED = "تعذّر إعادة فتح المعاملة: {reason}"
REOPEN_NOTE = "تعود المعاملة إلى حالة «قيد الدراسة والتحليل» وتبقى أحداثها السابقة كما هي."

SLA_TITLE = "تنبيهات المهل النظامية"
SLA_CAPTION = "المعاملات المفتوحة التي اقتربت مهلتها النظامية. لكل تنبيه P1 مسودة مراجعة واعتماد بشري."
SLA_MAX_DAYS = "أقصى عدد أيام عمل متبقية للتنبيه"
SLA_EMPTY = "لا توجد معاملات مفتوحة ضمن هذه المدة."
SLA_ALERT_LINE = "{case_id} — {subject} — المتبقي {days} يوم عمل"
SLA_ALERT_NO_DEADLINE = "غير محدد"
SLA_ALERT_FAILED = "تعذّر جلب التنبيهات: {reason}"
SLA_NOT_P1 = "ليست بأولوية P1: لا مسودة لها، تُتابَع في السجل."
SLA_PERSON = "الموظف"
SLA_STATUS = "الحالة"
SLA_PRIORITY = "الأولوية"
SLA_DEADLINE = "الموعد النظامي"

# ---------------------------------------------------------------------- Step 12 Phase C: Accountant Hub, Lock & Backup
NAV_ACCOUNTANT = "مركز المحاسب والأمان"
HUB_TITLE = "مركز المحاسب والأمان"
HUB_CAPTION = "تنظيف وتدقيق الرواتب (Zero-LLM افتراضياً)، فحص موارد الجهاز، القفل المحلي، والنسخ الاحتياطي المشفّر."
HUB_TAB_PAYROLL = "تنظيف وتدقيق الرواتب"
HUB_TAB_ASSISTANT = "المساعد المحلي وفحص الجهاز"
HUB_TAB_SECURITY = "الأمان والقفل والنسخ الاحتياطي"

# Lock screen & session controls
LOCK_SCREEN_TITLE = "الجلسة مقفلة"
LOCK_SCREEN_CAPTION = "أدخل رمز القفل أو كلمة المرور المحلية للمتابعة. تُقفل الجلسة تلقائياً عند الخمول."
LOCK_PASSWORD_LABEL = "رمز القفل / كلمة المرور"
LOCK_UNLOCK_BUTTON = "فتح الجلسة"
LOCK_NOW_BUTTON = "قفل الجلسة الآن"
LOCK_FAILED = "تعذّر فتح الجلسة: {reason}"
LOCK_IDLE_EXPIRED = "انتهت مهلة الخمول، فأُقفلت الجلسة تلقائياً لحماية البيانات."
LOCK_BACKOFF_NOTE = "المحاولات معلّقة مؤقتاً لمدة {seconds} ثانية."
LOCK_SETUP_HEADER = "قفل الجلسة المحلي وقفل الخمول"
LOCK_STATUS_ACTIVE = "القفل المحلي مفعّل (مهلة الخمول: {minutes} دقيقة)."
LOCK_STATUS_INACTIVE = "القفل المحلي غير مفعّل بعد. يُنصح بتفعيله على أجهزة المكاتب الحكومية."
LOCK_CURRENT_PASSWORD = "كلمة المرور الحالية"
LOCK_NEW_PASSWORD = "رمز قفل / كلمة مرور جديدة (6 خانات على الأقل)"
LOCK_CONFIRM_PASSWORD = "تأكيد كلمة المرور الجديدة"
LOCK_IDLE_SLIDER = "مهلة قفل الخمول (بالدقائق)"
LOCK_SAVE_BUTTON = "تفعيل / تحديث القفل المحلي"
LOCK_DISABLE_BUTTON = "تعطيل القفل المحلي"
LOCK_SAVED = "تم حفظ إعداد القفل المحلي بنجاح."
LOCK_DISABLED = "تم تعطيل القفل المحلي."
LOCK_MISMATCH = "كلمتا المرور غير متطابقتين."
LOCK_TOO_SHORT = "يجب ألا يقل رمز القفل عن 6 خانات."

# Encrypted backup & restore
BACKUP_HEADER = "النسخ الاحتياطي والاستعادة المشفّرة"
BACKUP_CAPTION = "يُحفظ ملف واحد مشفّر (AES-256-GCM) يضم قاعدة البيانات والملفات الأصلية وذاكرة التعلم. لا يُضمَّن مفتاح الهوية الوطنية السري داخل النسخة."
BACKUP_KEY_NOTE = "تذكير مهم: احتفظ بنسخة منفصلة وآمنة من NATIONAL_ID_HASH_KEY؛ لا يمكن استعادة البيانات المربوطة بالمفتاح على جهاز آخر بدونه."
BACKUP_EXPORT_HEADER = "إنشاء نسخة احتياطية مشفّرة"
BACKUP_PASSWORD_LABEL = "كلمة مرور تشفير النسخة (8 أحرف على الأقل)"
BACKUP_PASSWORD_CONFIRM = "تأكيد كلمة مرور التشفير"
BACKUP_EXPORT_BUTTON = "إنشاء وتجهيز النسخة المشفّرة"
BACKUP_DOWNLOAD_BUTTON = "تنزيل ملف النسخة (.hrabk)"
BACKUP_READY = "النسخة الاحتياطية المشفّرة جاهزة للتنزيل."
BACKUP_PASSWORD_SHORT = "يجب ألا تقل كلمة مرور النسخة الاحتياطية عن 8 أحرف."
BACKUP_FAILED = "تعذّرت عملية النسخ الاحتياطي: {reason}"
BACKUP_RESTORE_HEADER = "الاستعادة من نسخة مشفّرة"
BACKUP_RESTORE_WARNING = "تستبدل الاستعادة قاعدة البيانات والملفات الحالية بمحتوى النسخة بعد التحقق الكامل من كلمة المرور وسلامة الملفات."
BACKUP_RESTORE_FILE = "اختر ملف النسخة الاحتياطية (.hrabk)"
BACKUP_RESTORE_PASSWORD = "كلمة مرور فك التشفير"
BACKUP_RESTORE_CONFIRM = "أؤكد رغبتي في استبدال البيانات الحالية بهذه النسخة الاحتياطية"
BACKUP_RESTORE_BUTTON = "استعادة البيانات"
BACKUP_RESTORE_DONE = "تمت الاستعادة بنجاح ({count} ملف، تاريخ النسخة: {when})."
BACKUP_RESTORE_NEED_CONFIRM = "فعّل مربع التأكيد أولاً قبل الاستعادة."
BACKUP_RESTORE_FAILED = "تعذّرت الاستعادة (لم تُمس البيانات الحالية): {reason}"

# Payroll cleaning / audit tab
PAYROLL_EMPTY_DOCS = "لا توجد مستندات مكتملة المعالجة بعد. ارفع كشف رواتب من الصفحة الرئيسية أولاً."
PAYROLL_PICK_DOC = "اختر كشف الرواتب"
PAYROLL_PICK_COMPARE = "قارن مع كشف سابق (اختياري)"
PAYROLL_NO_COMPARE = "بدون مقارنة"
PAYROLL_RUN_BUTTON = "تشغيل التنظيف والتدقيق (Zero-LLM)"
PAYROLL_RUNNING = "يجري تشغيل التنظيف وبوابة الجودة بالكود فقط..."
PAYROLL_KPI_INPUT = "صفوف الإدخال"
PAYROLL_KPI_CLEAN = "الصفوف النظيفة"
PAYROLL_KPI_ISSUES = "صفوف الملاحظات"
PAYROLL_KPI_QA = "بوابة الجودة"
PAYROLL_QA_PASS = "ناجحة"
PAYROLL_QA_FAIL = "متوقفة"
PAYROLL_REPORT_HEADER = "ملخص التقرير"
PAYROLL_PROPOSED_HEADER = "قواعد ربط أعمدة مقترحة (تحتاج موافقتك)"
PAYROLL_APPROVE_RULE = "اعتماد وحفظ في الذاكرة"
PAYROLL_RULE_SAVED = "تم الحفظ: {message}"
PAYROLL_ISSUES_HEADER = "معاينة الملاحظات (issues)"
PAYROLL_CLEAN_HEADER = "معاينة الصفوف النظيفة"
PAYROLL_NO_ISSUES = "لا توجد ملاحظات في هذا الكشف."
PAYROLL_DOWNLOAD_HEADER = "تنزيل المخرجات (الأصل لم يُمس)"
PAYROLL_DL_BUNDLE = "تجهيز حزمة Excel (3 أوراق)"
PAYROLL_DL_CLEAN = "تجهيز clean.csv"
PAYROLL_DL_ISSUES = "تجهيز issues.csv"
PAYROLL_DL_READY = "اضغط لتنزيل الملف"
PAYROLL_FAILED = "تعذّر تشغيل فريق الرواتب: {reason}"

# Hardware probe & chat tab
HW_HEADER = "فحص مواصفات الجهاز (Hardware Probe)"
HW_REFRESH = "إعادة الفحص"
HW_TIER = "المستوى المختار"
HW_MODEL = "النموذج الموصى به"
HW_NO_MODEL = "بدون (Zero-LLM)"
HW_RAM = "الذاكرة"
HW_GPU = "البطاقة الرسومية"
HW_NO_GPU = "غير متوفرة"
HW_DISK = "القرص الحر"
HW_OLLAMA_ON = "Ollama المحلي متاح"
HW_OLLAMA_OFF = "Ollama المحلي غير متاح (يعمل Zero-LLM)"
CHAT_HEADER = "المساعد المحلي لقسم الرواتب"
CHAT_CAPTION = "يعمل بالتوجيه الكودي (Zero-LLM) افتراضياً. لا تُرسَل أي بيانات خارج هذا الجهاز."
CHAT_USE_LLM = "استخدام نموذج Ollama المحلي (عند توفره)"
CHAT_PLACEHOLDER = "اكتب طلبك مثل: نظّف الكشف، أو افحص المجاميع، أو قارن بالشهر السابق..."
CHAT_APPROVAL_NOTE = "إجراء حساس يحتاج موافقتك الصريحة من تبويب تنظيف وتدقيق الرواتب قبل أي كتابة أو تصدير."
CHAT_FAILED = "تعذّر تنفيذ الطلب: {reason}"

