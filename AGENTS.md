# نظام ولوحة تحكم ذكية لتحليل واستخراج وتعديل المستندات

## ملخص المعمارية

نظام ولوحة تحكم ذكية لتحليل واستخراج وتعديل المستندات: استخراج وتحليل وتعديل المستندات بذكاء مع تعلم تراكمي
بناء نظام تفاعلي ولوحة تحكم (Dashboard) قوية لاستخراج البيانات بدقة عالية من مختلف أنواع الملفات (PDF، Word، Excel)، تحليلها وعرضها بصرياً، مع إمكانية التعديل على الملفات وإعادة تصديرها، ودعم آلية تعلم تراكمي ذاتي لتحسين دقة الاستخراج تلقائياً بناءً على تصحيحات المستخدم.
Stack: Frontend: Streamlit; Backend: FastAPI + Uvicorn; PDF: PyMuPDF (النص وتحويل الصفحات إلى صور) + pdfplumber (الجداول); OCR: Tesseract عبر pytesseract (العربية والإنجليزية); Excel/CSV: openpyxl (قراءة وكتابة بالحفاظ على التنسيق) + pandas (CSV والتحليل); Word: python-docx; Relational DB: SQLite عبر SQLAlchemy; Vector Store: ChromaDB; LLM: واجهة HTTP قابلة للضبط (المزود والنموذج من متغيرات البيئة); Validation: Pydantic; Testing: pytest + httpx; Packaging: Docker Compose
MVP: واجهة مستخدم لرفع المستندات المتعددة (Drag & Drop); عرض فوري للبيانات المستخرجة في جداول تفاعلية قابلة للفرز والفلترة; رسوم بيانية وتصورات إحصائية آلية للبيانات المستخرجة; محرك قراءة واستخراج يدعم PDF (نصوص ومصورة عبر OCR)، Excel (.xlsx, .csv)، و Word (.docx); الاعتماد على مخطط استخراج منظم (Pydantic / Structured JSON Schema); إمكانية تعديل القيم المستخرجة مباشرة من خلال لوحة التحكم (Editable Table / Inline Edit)
Design: تصميم عصري ونظيف مع التركيز على سهولة القراءة والتفاعل. استخدام بطاقات (cards) لتنظيم المحتوى وعناصر واجهة مستخدم واضحة.
Language: اللغة العربية هي الأساس مع دعم اتجاه RTL (من اليمين إلى اليسار). يجب أن تكون الواجهة قابلة للتعريب بسهولة للغات أخرى.

المواصفات الكاملة في `blueprint.md`.

<!-- planning-studio:skills:begin -->
## المهارات

| المهارة | الحزمة | السبب |
| :--- | :--- | :--- |
| smart-document-agent-conventions | custom | اتفاقيات المشروع الصارمة: حدود النطاق، البنية، الخصوصية، والـ API وفق `blueprint.md` |
| vulnerability-scanner | security-redteam | الأمان: فحص ثغرات OWASP، حقن النصوص/Prompt Injection، التحكم بالوصول `X-API-Key`، وحماية الأسرار وPDPL |
| clean-code | core | المنطق وجودة الكود: تبسيط المنطق، حراس الشروط المبكرة، منع التكرار والهندسة الزائدة |
| python-patterns | python-data | بايثون والمنطق الخلفي: أنماط FastAPI وPydantic والتزامن والـ typing |
| testing-patterns | backend-api | الاختبارات: أنماط اختبارات الوحدة والتكامل والـ Mocking لـ `pytest` و`httpx` |
| api-patterns | core | الباك إند: تصميم مسارات REST، المصادقة، الترقيم، وصيغ الاستجابة |
| database-design | python-data | قاعدة البيانات: نمذجة SQLAlchemy/SQLite، الفهارس، والترقيات الآمنة |
| developing-with-streamlit | python-data | الواجهة: تطوير لوحة تحكم Streamlit وإدارة `session_state` والأداء |
| i18n-localization | ui-ux-design | التعريب: دعم اللغة العربية واتجاه RTL ومنع النصوص الصلبة |

المهارات مثبتة في `.claude/skills` و `.agents/skills` وتُحمَّل عند الحاجة فقط؛ لا تُنسخ نصوصها هنا. قائمة ما حُقن وأسبابه في `skills.manifest.json`.
<!-- planning-studio:skills:end -->
