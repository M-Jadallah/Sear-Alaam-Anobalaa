# النشر على Coolify — VPS بذاكرة 2GB

الرابط الافتراضي: `https://sear-alaam-anobalaa.jadallah.work` (قابل للتخصيص عبر `SIYAR_PUBLIC_ORIGIN`).

## مسارا النشر المعتمدان (Coolify Managed Compose Mode)

يُدار النشر في Coolify بوضع **Docker Compose المُدار (Raw Compose = معطّل، وهو الوضع الافتراضي)**. لا يحتوي ملف Compose على `name:` علوي أو ملصقات موجهات Traefik اليدوية (`traefik.http.*`) أو مراجع YAML (`x-*`/`<<:`) أو صيغة `:?` لتوافق محلل Coolify؛ تتصل خدمة `web` وحدها بشبكة `coolify` الخارجية إلى جانب `private` مع تثبيت `traefik.docker.network=coolify` حتى يصل وكيل Traefik إلى منفذ `8080` دون أن يختار الشبكة الداخلية، بينما تبقى خدمات `init` و`siyar-api` و`backup` معزولة تمامًا داخل الشبكة الداخلية `private`. اسم خدمة الواجهة الخلفية الداخلي هو `siyar-api` لمنع تصادم أسماء DNS مع التطبيقات الأخرى.

| المسار | الفرع والملف | البحث الدلالي ONNX | البناء على VPS | الملاءمة |
|---|---|---|---|---|
| **1. نشر مباشر من `main`** | الفرع `main` · `/docker-compose.yml` | معطّل/غير مضمّن (بحث لفظي وذكي لفظي فوري، وتدهور آمن لـ`/api/ready`) | يبني `siyar-api` و`web` على VPS | تشغيل فوري دون انتظار سجل GHCR؛ يتطلب **swap ≥ 2GiB** على VPS ذي 2GB RAM أثناء بناء `web` بـVite/Node |
| **2. نشر الإنتاج الكامل (موصى به)** | الفرع `production` · يُولّد من `deploy/docker-compose.release.yml` ببصمات `@sha256:` ثابتة | كامل دون إنترنت (`arabic-retrieval-v1`: الفهرسان السياقي والفقرات + الصرف) | **صفر بناء على VPS**؛ سحب صور جاهزة فقط | الأفضل لـVPS بذاكرة 2GB: اجتاز بوابة 80% للأسئلة الوصفية واختبار الحاويات |

لا يستعمل التطبيق أي API مدفوعة أو مفتاح استدلال في أي من المسارين. تعتمد مهمة البناء الآلي في GitHub Actions على حصة Actions وذاكرة التخزين المخبأ؛ فشل الاختبارات أو التقييم أو بوابة الخصوصية يمنع تحديث فرع `production`. يدعم التشغيل اليدوي خيار `prepare_only` لتجهيز الأصول وتخزينها في cache دون دفع صور. تفاصيل النماذج ورخصها في [إشعارات النماذج](MODEL_NOTICES.md)، والحالة المقاسة في [تقرير التحقق](DEPLOYMENT_QA.md).

لإعادة بناء الفهارس الدلالية على جهاز Linux خارج VPS:

```sh
SIYAR_MODEL_PROFILE=arabic-retrieval-v1 \
SIYAR_MODEL_DIR="$PWD/deploy/artifacts/models" \
SIYAR_ONNX_TOKENIZER=rust SIYAR_CPU_THREADS=2 \
python -m backend.semantic prepare --runtime onnx-portable \
  --directory deploy/artifacts/semantic --batch-size 16
```

## المسار 1: النشر المباشر من `main` على Coolify

1. تحقق من إشارة سجل A للدومين إلى VPS (وأزل أي سجل AAAA لا يعمل). على VPS بذاكرة 2GB تأكد من وجود ملف swap (≥ 2GiB) لتغطية ذروة بناء `web` (Node/Vite).
2. في Coolify أنشئ موردًا جديدًا من نوع **Docker Compose** مرتبطًا بالمستودع `M-Jadallah/Sear-Alaam-Anobalaa` على الفرع `main`، مع `Base Directory = /` و`Docker Compose Location = /docker-compose.yml`، وأبقِ **Raw Compose = معطّل (OFF)**.
3. رُتّبت خدمة `web` أولًا في `docker-compose.yml` (و`deploy/docker-compose.release.yml`) ليُسنِد Coolify الدومين تلقائيًا إلى `web` بدل `init`؛ من إعدادات الخدمة `web` (حقل **Domains for `web`**) عيّن الدومين مع المنفذ الداخلي `:8080` صراحةً (مثل `https://sear-alaam-anobalaa.jadallah.work:8080`) ليوجه Traefik الطلبات إلى منفذ nginx الداخلي `8080` بينما يزور المستخدمون الدومين قياسيًا دون `:8080`. **لا تُرفق أي Domains بخدمة `init` مطلقًا** لأنها حاوية تشغيل لمرة واحدة تغلق بعد التهيئة فتسبب خطأ `no available server` في Traefik. وإذا أضفت نطاق `www.<domain>`، ففعّل في Coolify خيار **Domain redirect → Redirect to non-www** ولا تترك `www.` يخدم التطبيق مباشرة دون إعادة توجيه، لأن `__Host-siyar_session` و`SIYAR_PUBLIC_ORIGIN` يفرضان أصلًا قانونيًا واحدًا.
4. أضف متغيرات البيئة في Coolify وتأكد من تفعيل **Available at Runtime** لها (ولا تضعها في Git أبدًا):
   - `SIYAR_ADMIN_USERNAME`: اسم المدير.
   - `SIYAR_ADMIN_PASSWORD`: كلمة مرور بين 14 و1024 حرفًا (يرفض التطبيق القيم الناقصة أو النصوص الافتراضية). إذا احتوت كلمة المرور على `$` أو `#` ففعّل خيار **Is Literal** (`literal=true`) في Coolify لمنع استبدال المتغيرات أو اقتطاع التعليق عند `#`.
   - `SIYAR_PUBLIC_ORIGIN` *(اختياري إذا طابق الدومين الافتراضي)*: أصل HTTPS الكامل المطابق لدومين Coolify دون شرطة أخيرة، مثل `https://sear-alaam-anobalaa.jadallah.work`. يقرأ فحص صحة `siyar-api` و`nginx` اسم المضيف ديناميكيًا من هذا المتغير.
5. انشر التطبيق. تعرف كل خدمة طويلة التشغيل (`web` و`siyar-api` و`backup`) كتلة Docker `healthcheck:` صريحة (إضافةً إلى `HEALTHCHECK` داخل `deploy/web.Dockerfile`)، بينما تستخدم `init` خيار `exclude_from_hc: true`. تفك خدمة `init` حزمة `deploy/seed` إلى وحدة `siyar-library-data` مرة واحدة ثم تبدأ `siyar-api` و`web` و`backup`. افتح `/api/ready` ثم `/login`. في هذا المسار يعيد `/api/ready` الحالة `200` مع `semantic_ready: false` ويعمل البحث اللفظي والمعاينة اللفظية بالكامل دون إنترنت.

## المسار 2: التهيئة الخاصة لـGHCR ثم النشر الكامل من `production`

**شرط قبل رفع صور التطبيق:** يجب أن توجد حزمتا `sear-alaam-anobalaa-api` و`sear-alaam-anobalaa-web` على `ghcr.io/m-jadallah/...` بخصوصية `private` وبحظر مؤكد للسحب المجهول (`401`/`403`). ترفض `publish_release.py` و`deploy.yml` الدفع إذا كانت أي حزمة مفقودة أو عامة، وتعيد التحقق من الخصوصية والسحب المجهول بعد الدفع قبل تحديث `production`. **لا تُلغى بوابة الخصوصية لتجاوز العائق.**

> **سبب فشل المحاولات السابقة والحل المعتمد:** المستودع `M-Jadallah/Sear-Alaam-Anobalaa` عام تحت حساب شخصي (`users/M-Jadallah`). إنشاء حزمة GHCR جديدة باستخدام `GITHUB_TOKEN` أو بوجود `LABEL org.opencontainers.image.source` يربطها تلقائيًا بالمستودع العام فتُنشأ بخصوصية `public` (ولا تسمح GitHub بإعادة حزمة عامة إلى `private` ولا توفر REST API لتعديل الخصوصية). لذلك أُزيل `LABEL org.opencontainers.image.source` من ملفات Docker و`registry-bootstrap.yml`، وتُنشأ الحزمتان أول مرة **غير مرتبطتين** عبر رمز PAT كلاسيكي مستقل:

1. أنشئ رمز **Personal Access Token (classic)** من حساب `M-Jadallah` بصلاحيات `write:packages` و`read:packages` و`delete:packages` فقط، واحفظه في أسرار المستودع باسم `GHCR_BOOTSTRAP_TOKEN`.
2. شغّل مهمة GitHub Actions اليدوية **`Bootstrap private unlinked GHCR packages using empty images`** (`.github/workflows/registry-bootstrap.yml`). تدفع المهمة صورة `FROM scratch` فارغة بلا بيانات تطبيق وبدون ملصق `org.opencontainers.image.source`، وتتحقق من `visibility == "private"` وحظر السحب المجهول (وتسحب الصورة تلقائيًا إن لم تتحقق الخصوصية).
3. في واجهة GitHub (خطوة واحدة لكل حزمة):
   - افتح `https://github.com/users/M-Jadallah/packages/container/sear-alaam-anobalaa-api/settings` و`.../sear-alaam-anobalaa-web/settings`.
   - من **Manage Actions access → Add Repository** أضف `M-Jadallah/Sear-Alaam-Anobalaa` بصلاحية **Write** (أو **Admin** لتفعيل التنظيف التلقائي للإصدارات الأقدم من آخر إصدارين).
   - **لا تفعّل** خيار *"Inherit access from source repository"* ولا تغيّر الرؤية إلى Public.
   - *(اختياري)* يمكنك أيضًا حفظ رمز PAT كلاسيكي بصلاحيات الحزم في سر المستودع `GHCR_TOKEN`؛ تستخدم المهام `secrets.GHCR_TOKEN || secrets.GITHUB_TOKEN`.
4. شغّل مهمة `Verify, build and publish Coolify release` (`.github/workflows/deploy.yml`) وانتظر نجاحها وإنشاء/تحديث فرع `production` (يقرأ `scripts/publish_release.py` القالب `deploy/docker-compose.release.yml` ويولّد `docker-compose.yml` ببصمات `@sha256:` ثابتة مع `deploy/release.json`).
5. في Coolify:
   - في **Servers → السيرفر → Registries** سجّل الدخول إلى `ghcr.io` باسم `M-Jadallah` وبرمز PAT كلاسيكي بصلاحية **`read:packages` فقط**.
   - اربط المورد بفرع `production`، مع `/docker-compose.yml` و**Raw Compose = معطّل (OFF)**؛ تأكد من إسناد الدومين إلى خدمة `web` فقط (منفذ داخلي `8080`، فهي الأولى في `deploy/docker-compose.release.yml`، ولا تُرفق الدومين بـ`init` أبدًا). وإذا أضفت `www.<domain>` ففعّل **Domain redirect → Redirect to non-www** لأن `__Host-siyar_session` و`SIYAR_PUBLIC_ORIGIN` يفرضان أصلًا قانونيًا واحدًا.
   - أضف `SIYAR_ADMIN_USERNAME` و`SIYAR_ADMIN_PASSWORD` و`SIYAR_PUBLIC_ORIGIN` مع تفعيل **Available at Runtime**، وفعّل **Is Literal** (`literal=true`) لـ`SIYAR_ADMIN_PASSWORD` إذا احتوت `$` أو `#`، ثم فعّل Auto Deploy لفرع `production`. جميع الخدمات طويلة التشغيل (`web` و`siyar-api` و`backup`) مزوّدة بـ`healthcheck:` (إضافةً إلى `HEALTHCHECK` في `deploy/web.Dockerfile`) وخدمة `init` مضبوطة بـ`exclude_from_hc: true`.
   - بعد التشغيل افتح `/api/ready` ثم `/api/semantic/status` وتأكد من جاهزية الفهرسين الدلاليين، وادخل من `/login`.

تغيير كلمة مرور المدير في Coolify وإعادة تشغيل `siyar-api` يحدث التجزئة ويلغي الجلسات السابقة (مدة الجلسة 8 ساعات، وتسجّل قرارات المراجعة باسم الحساب المصادق عليه).

مراجع: [Coolify Docker Compose](https://coolify.io/docs/applications/builds/docker-compose)، [صلاحيات GHCR](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry).

## استكشاف أعطال Coolify الشائعة

- **`no available server` من Traefik:** سببه غالبًا ربط الدومين في Coolify بخدمة `init` بدل `web` (لأن `init` تنتهي وتخرج بعد التهيئة)، أو اختيار منفذ داخلي غير `8080` على `web`. انقل الدومين إلى خدمة `web` بالمنفذ `:8080` وأزل أي دومين عن `init`.
- **تحذير `No healthcheck is configured` في Coolify:** يجب أن تعرّف كل خدمة طويلة التشغيل (`web` و`siyar-api` و`backup`) كتلة `healthcheck:` في ملفي Compose مع `HEALTHCHECK` في `deploy/web.Dockerfile`، بينما تحمل `init` السطر `exclude_from_hc: true`.
- **حالة HTTP 400 على نطاق `www.`:** لا تترك `www.<domain>` يخدم التطبيق مباشرة مع تعطيل التحويل، لأن التطبيق يثبّت المضيف على أصل واحد (`SIYAR_PUBLIC_ORIGIN` وكوكي `__Host-siyar_session`). فعّل في Coolify خيار **Domain redirect → Redirect to non-www**.
- **اقتطاع كلمة مرور `SIYAR_ADMIN_PASSWORD` أو رفضها عند وجود `#` أو `$`:** يفسّر محلل `.env` في Docker/Coolify الرمز `$` كمتغير و`#` كبداية تعليق ما لم يُفعّل خيار **Is Literal** (`literal=true`). فعّل **Is Literal** وتأكد من تفعيل **Available at Runtime** ثم أعد نشر `siyar-api`.

## البيانات وميزانية الموارد

المصدر محفوظ حرفيًا وبصمته `7ae7f691ffe236f5b888f5dfdf18becd9e5ea17ab6b5851528db5efd333886c0` (5943 ترجمة و129006 مقاطع). حزمة التهيئة `deploy/seed` (`siyar-seed-v1`) لقطة SQLite متسقة بحجم `319,201,280` بايت وبصمة `2ca69dd7b3ab4439deb5b1bf237c6d70c62ff5af54c07b522bc48219d3c1c6f3`، مضغوطة ومقسّمة إلى **5 أجزاء** لا يتجاوز الواحد 20MiB (`part000`–`part003` بحجم `20,971,520` بايت و`part004` بحجم `9,192,562` بايت؛ المجموع `93,078,642` بايت)، مع جرد كامل لـ**28 جدولًا** (`table_inventory`) يشمل **50 ترجمة محرّرة في 10 دفعات (1–50)** و1099 شاهدًا موضوعيًا و2636 سجل تغطية و1038 مرادفًا و15 توضيح عنوان وجدول `curation_footnote_links` والفهارس اللفظية الجاهزة (الإصدار `2`: 129006 صفًا في `lexical_segments_fts` و6850 في `lexical_bridges_fts`) بحيث يبدأ `init` دون إعادة بناء FTS5.

تفك خدمة `init` الحزمة إلى وحدة `siyar-library-data` مرة واحدة فقط، ولا تستبدل قاعدة قائمة ولو حوت مراجعات أحدث، وتأخذ نسخة `before-migration` قبل ترحيل المخطط. لا تنشئ `siyar-api` في وضع الإنتاج قاعدة فارغة عند غياب الملف كي لا تعطل `init`. حذف التطبيق مع اختيار حذف الوحدات، أو `docker compose down -v`، يحذف البيانات؛ أمر `down` العادي يحفظها.

ميزانية الحاويات المحدّثة على VPS بذاكرة 2GB (بحد RAM = RAM+swap لكل حاوية):

| الخدمة | حد الذاكرة | حد المعالج | `/tmp` | ملاحظة تشغيلية |
|---|---:|---:|---:|---|
| `init` | **512MiB** | 0.5 CPU | 32MiB | حاوية تشغيل لمرة واحدة (`restart: 'no'`) وتنتهي قبل بدء `siyar-api` (صفر ذاكرة مستمرة) |
| `siyar-api` | **1024MiB** | 1.0 CPU | 32MiB | `pids_limit: 96`، عامل استدلال واحد وخيط CPU واحد، 3 طلبات منتظرة، 429 للخامس، مهلة 60 ثانية، وحد 2 خيط لقراءة SQLite و16 اتصالًا متزامنًا |
| `web` | **64MiB** | 0.1 CPU | 16MiB | `nginxinc/nginx-unprivileged`، `client_max_body_size 256k`، حدود سرعة `login`/`semantic`/`public`، وتخزين مؤقت محدّد للاستجابات |
| `backup` | **128MiB** | 0.25 CPU | 32MiB | ضغط gzip متدفق بتفريغ ذاكرة القرص كل 16MiB ومهلة لقطة 300 ثانية |

مجموع الحاويات المستمرة عند الذروة النظرية = `1024 + 64 + 128 = 1216MiB` (أقل من سقف القبول `1229MiB`). افحص دومًا استخدام Coolify والتطبيقات الأخرى على المضيف نفسه؛ حدود الحاويات لا تضمن وحدها هامش الذاكرة الحرة على المضيف.

## النسخ والاستعادة والرجوع

تبدأ النسخة اليومية بعد جاهزية `siyar-api` وتتكرر كل 24 ساعة بمهلة لقطة 300 ثانية وضغط gzip مستوى 3 مع تفريغ دوري لذاكرة القرص، وقفل تنسيق مستقل `.backup-coordination.sqlite3`، واستعادة تلقائية بتباطؤ تدريجي عند الأخطاء العابرة وإغلاق آمن عند `SIGTERM`. يُحتفظ بـ3 نسخ يومية ونسخة `before-migration` واحدة لكل قاعدة (`library` و`auth`). هذه النسخ محلية على نفس VPS ولا تغني عن نسخة خارجية.

في Terminal خدمة `backup` لنسخة فورية:

```sh
python -m backend.deployment backup --folder /backups
```

للتحقق الصارم واستعادة نسخة مع بيانها `.sqlite3.gz.manifest.json` إلى ملف جديد:

```sh
python -m backend.deployment restore --require-manifest --archive /backups/library-daily-TIMESTAMP.sqlite3.gz --db /backups/restored.sqlite3
python -m backend.deployment inventory --db /backups/restored.sqlite3
python -m backend.deployment verify --db /backups/restored.sqlite3
```

### استعادة محلية على Windows PowerShell دون إعادة الاستيراد

```powershell
$env:SIYAR_DB = (Resolve-Path 'data/library.sqlite3').Path
python -m backend.deployment backup --folder ./data/backups

$archive = './data/backups/library-daily-TIMESTAMP.sqlite3.gz'
$restored = Join-Path $PWD 'data/restored-library.sqlite3'
python -m backend.deployment restore --require-manifest --archive $archive --db $restored
python -m backend.deployment inventory --db $restored
$env:SIYAR_DB = $restored
```

لاستعادة قاعدة الإنتاج: أوقف `siyar-api` و`backup`، احتفظ بالقاعدة الحالية وملفي WAL/SHM، تحقق من النسخة المستعادة ثم ثبّتها بملكية **`UID/GID 10001:10001`** وأعد التشغيل. للرجوع البرمجي انشر الـcommit السابق من فرع `production` عبر Coolify دون مساس بوحدات التخزين. لا تستخدم `docker system prune` على سيرفر مشترك؛ احذف صور هذا التطبيق الأقدم من آخر إصدارين فقط وتأكد من بقاء 2GiB فارغة على القرص قبل التحديث.

## الاختبار وما لا يقاس عن بعد

تشغيل محلي:

```sh
python -m pytest -q
npm --prefix frontend ci
npm --prefix frontend run build
SIYAR_E2E_SKIP_WEBSERVER=1 npm --prefix frontend run test:e2e -- production-auth.spec.ts
```

يفحص `scripts/container_qa.py` حاويات Linux فعلية معزولة على شبكة داخلية لـ`siyar-api`، والمسار الحقيقي عبر `web` (nginx) للـSPA و`/api/live` و`/api/ready` وحماية `Host` والبحث اللفظي والهجين والدخول/الخروج وحمولات >32KiB، وحدود الذاكرة وcgroup، وإعادة الإنشاء، والنسخ والاستعادة الصارمة بـ`require_manifest=True`، وسلامة بنية `docker-compose.yml`. ملفات الأدلة تحفظ في artifact باسم `deployment-verification`.

تتطلب أداة `backend.production_probe` علامة `SIYAR_DISPOSABLE_QA=1` ولا تعمل على قاعدة الإنتاج. قياس VPS النهائي (هامش RAM ≥ 200MiB مع Coolify، صفر OOM، وp95 ≤ 30 ثانية، وإعادة التشغيل والرجوع) يلزم إجراؤه على VPS الفعلي بعد النشر.

## المصدر والحقوق

تعرض صفحة المصدر هوية نص OpenITI والطبعة وحدود التغطية والنقص المعروف. توثق [إرشادات OpenITI](https://github.com/OpenITI/documentation/blob/master/index.md) رخصة CC BY-NC-SA 4.0 مع وجوب الإسناد والرابط والتنبيه إلى الإضافات التحريرية، ولا تنقل رخصة البيانات تلقائيًا إلى شيفرة التطبيق أو تثبت حقوق الطبعة المحققة.
