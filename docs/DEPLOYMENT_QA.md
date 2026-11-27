# تحقق النشر — الحالة الحالية وسجل القياس

> **حالة الإصدار:** نجح قبول التطبيق داخل حاويات Linux المحدودة في قياس 29 أكتوبر 2026، ثم أُعيدت هندسة مسار النشر (Coolify Managed Compose + المسار المزدوج `main`/`production` + تهيئة GHCR الخاصة غير المرتبطة بالمستودع العام + ترقية ميزانيات `init` و`backup` واختبار مسار `nginx` الحقيقي). **لم يُعد تشغيل قياس حاويات Linux أو نشر VPS بعد التعديلات الأخيرة**؛ الأرقام أدناه توثّق قياس 29 أكتوبر كما أُجري فعليًا، وما تغيّر بعده بانتظار إعادة التشغيل والتحقق.

## القياس المسجّل (29 أكتوبر 2026)

القياسات والبصمات الكاملة في [DEPLOYMENT_RESULT.json](DEPLOYMENT_RESULT.json)، من [مهمة قبول الإصدار](https://github.com/M-Jadallah/Sear-Alaam-Anobalaa/actions/runs/40894770960) على شيفرة `08591cfd42201f4615b6964b25f1432b147918f8` (لقطة `deploy/seed` ذات 20 ترجمة / 4 دفعات):

| الفحص | النتيجة المسجّلة |
|---|---|
| Python على Linux | 284 نجح، 5 تجاوز قبل استعادة أصول النماذج، دون إخفاق |
| الواجهة والدخول عبر HTTPS | نجح؛ الكمبيوتر والجوال والقارئ العام وحماية المراجعات |
| البحث الوصفي المعروف، أول 10 نتائج | 16/20 = **80%** (بصمة التقييم `9e901b8e5327bff3d4a3f9b14753afda424ef7faf766fcef9dc34367e6c478d9`) |
| جميع أسئلة التقييم | 25/30 = 83.33% |
| البحث الفعلي داخل Docker عبر HTTP | 30 استعلامًا hybrid، مع شواهد مطابقة حرفيًا |
| p95 الدافئ داخل الحاوية | **24.831 ثانية**؛ الوسيط 18.511 ثانية |
| أعلى مجموع ذاكرة بالعينات | 764.623MiB |
| مجموع قمم cgroup، شامل ذاكرة الملفات | **879.098MiB** (بلغ `backup` سقف 96MiB بـ3576 تقييدًا عند الحد القديم) |
| OOM / oom_kill / oom_group_kill | صفر أثناء القياس |
| إعادة إنشاء الخدمات والنسخ والاستعادة | نجح |
| حجم الصور (غير مضغوط) | API: `1,129,680,812` بايت · web: `55,227,525` بايت |

## سبب عائق GHCR السابق والإصلاح المُنفّذ

1. **السبب الجذري:** في تشغيل 29 أكتوبر ([سحب الحزم](https://github.com/M-Jadallah/Sear-Alaam-Anobalaa/actions/runs/40901159998) و[اختبار الصورة الفارغة](https://github.com/M-Jadallah/Sear-Alaam-Anobalaa/actions/runs/40901589639)) أُنشئت حزمتا `sear-alaam-anobalaa-api` و`sear-alaam-anobalaa-web` بخصوصية `public` تلقائيًا، لأن المستودع عام تحت حساب شخصي (`users/M-Jadallah`) وكانت ملفات Dockerfile ومهمة `registry-bootstrap.yml` تضمّن `LABEL org.opencontainers.image.source` وتدفع بـ`GITHUB_TOKEN`، ما ربط الحزم الجديدة بالمستودع العام فور إنشائها وأورثها رؤيته العامة. وبما أن GitHub تمنع إعادة حزمة عامة إلى `private` ولا توفر REST API لتغيير الخصوصية، توقّف إنشاء فرع `production`.
2. **الإصلاح المنفّذ في الشيفرة ومسارات CI:**
   - إزالة `LABEL org.opencontainers.image.source` من `deploy/api.Dockerfile` و`deploy/web.Dockerfile` و`.github/workflows/registry-bootstrap.yml`.
   - تحديث `registry-bootstrap.yml` ليشترط سر `GHCR_BOOTSTRAP_TOKEN` (رمز PAT كلاسيكي بصلاحيات الحزم)، وينشئ الحزمتين كحزم `private` غير مرتبطة، ويتحقق من `visibility == "private"` وحظر السحب المجهول (`401`/`403`) قبل طباعة خطوات منح **Manage Actions access** في واجهة GitHub (دون تفعيل الوراثة من المستودع).
   - الإبقاء على بوابة الخصوصية الصارمة 100% في `scripts/publish_release.py` (مع فحص `visibility == "private"` وفحص السحب المجهول بعد الدفع، ودعم الحزم الخاصة غير المرتبطة ضمن القائمة البيضاء الصارمة للمالك `M-Jadallah` دون السماح بأي حزمة مرتبطة بمستودع آخر).
   - دعم المسار المزدوج في [دليل النشر](DEPLOYMENT.md): نشر مباشر فوري من `main` عبر `/docker-compose.yml` (بوضع Coolify Managed Compose، مع `siyar-api` ومجلدات أصول دلالية اختيارية للبحث اللفظي)، ونشر الإنتاج الكامل عبر القالب `deploy/docker-compose.release.yml` الذي يحوله `publish_release.py` إلى `docker-compose.yml` ببصمات `@sha256:` ثابتة على فرع `production`.

## تحديثات الاعتمادية والميزانية المعلقة لإعادة القياس

- **البيانات و`deploy/seed`:** أُعيد تغليف `deploy/seed` (`siyar-seed-v1`) من القاعدة المتحقّق منها `data/library.sqlite3` في **5 أجزاء** (`93,078,642` بايت إجمالًا، كل جزء `<= 20MiB`) بحجم قاعدة `319,201,280` بايت وبصمة `2ca69dd7b3ab4439deb5b1bf237c6d70c62ff5af54c07b522bc48219d3c1c6f3`، مع جرد كامل لـ**28 جدولًا** (**50 ترجمة محرّرة في 10 دفعات 1–50**، 1099 شاهدًا موضوعيًا، 2636 تغطية، 1038 مرادفًا، 15 توضيح عنوان، `curation_footnote_links`، وفهارس `lexical_index_versions` الإصدار 2 الجاهزة: 129006 في `lexical_segments_fts` و6850 في `lexical_bridges_fts`). اجتازت الحزمة دورة `init` (`0.004s` للتحقق دون إعادة بناء FTS5 و`final_wal_bytes=0`) و`verify` و`inventory` و`backup` و`restore --require-manifest`.
- **الميزانيات واختبار الحاويات:** رُفعت حدود `init` إلى `512MiB` (`32m /tmp`) و`backup` إلى `128MiB` و`0.25 CPU` (`32m /tmp`) مع تفريغ دوري لذاكرة القرص أثناء ضغط gzip ومهلة لقطة 300 ثانية؛ وتوسّع `scripts/container_qa.py` لاختبار مسار `nginx → siyar-api` الحقيقي (بما فيها `Host`، وحمولات >32KiB، والدخول والخروج، و`require_manifest=True` عند الاستعادة) مع التحقق من بنية `docker-compose.yml`.
- **مفتاح الـcache ومهام Actions:** يشمل `scripts/asset_cache_key.py` الآن بصمات ملفات الفهرسة والتصدير والتطبيع في `backend/`، وتستخدم مهام النشر والفحص `secrets.GHCR_TOKEN || secrets.GITHUB_TOKEN`، مع إيقاف تشغيل خوادم Playwright الإضافية أثناء `production-auth.spec.ts` عبر `SIYAR_E2E_SKIP_WEBSERVER=1`.

## ما بقي للتحقق قبل اعتماد النشر النهائي

1. **للمسار الكامل (`production`):** إضافة `GHCR_BOOTSTRAP_TOKEN` وتشغيل `registry-bootstrap.yml` ثم منح Actions صلاحية Write/Admin في إعدادات الحزمتين دون تفعيل الوراثة، ثم تشغيل `deploy.yml` لتحديث قياسات Linux وcgroup والـp95 في `DEPLOYMENT_RESULT.json` وإنشاء فرع `production`.
2. **على VPS الفعلي في Coolify:** قياس هامش RAM ≥ 200MiB مع Coolify، وتأكيد صفر OOM وإعادة تشغيل، وp95 ≤ 30 ثانية (في مسار `production`)، وHTTPS الحقيقي وروابط القارئ، واختبار إعادة تشغيل VPS والرجوع لإصدار سابق. لا يُعلن اكتمال قياس VPS من نجاح CI وحده.
