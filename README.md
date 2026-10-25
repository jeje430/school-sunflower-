# مدرسة دوار الشمس

منظومة مدرسة عربية (من اليمين إلى اليسار) على Django وPostgreSQL. الحسابات والرسوم والحضور والمصروفات والصندوق تُدار من المتصفح. الأسرار لا تُكتب في هذا الملف ولا تُرفع مع الكود.

## المتطلبات

- Python 3.12 أو أحدث
- PostgreSQL 14 أو أحدث
- مستودع خاص. لا ترفع هذا المشروع إلى مستودع عام.

## التشغيل المحلي

من مجلد المشروع في PowerShell:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
```

افتح `.env` وضع قيم هذا الجهاز فقط: مفتاح Django طويلًا وعشوائيًا، واسم قاعدة PostgreSQL ومستخدمها وكلمة مرورها. اترك اسم القاعدة `sunflower`. لا تضع هذه القيم في git.

أنشئ قاعدة فارغة بالاسم نفسه في PostgreSQL، ثم:

```powershell
.\.venv\Scripts\python.exe manage.py migrate
.\.venv\Scripts\python.exe manage.py create_admin
.\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8000
```

`create_admin` يطبع رمز الدخول مرة واحدة في الطرفية. لا تحفظ الرمز في ملف داخل المشروع. افتح `http://127.0.0.1:8000/` وادخل بالبريد والرمز.

## الاختبارات

```powershell
.\.venv\Scripts\python.exe manage.py test --keepdb
```

الاختبارات تستخدم قاعدة `test_sunflower` ولا تكتب في قاعدة المدرسة.

## قاعدة التجربة

بيانات العرض تعيش في قاعدة منفصلة اسمها `sunflower_demo`. لا تغيّر `POSTGRES_DB` داخل `.env`. التفاصيل في `docs/demo-database.md`. أمر `seed_demo` يطبع رموز الدخول مرة واحدة؛ لا تلصقها في المستودع.

## ما لا يُرفع

`.env`، مجلدات `media/` و`private/`، البيئات الافتراضية، وملفات قواعد البيانات والنسخ الاحتياطية. الشعار العام وحده يُخدم من الموقع؛ المرفقات والصور والختم تبقى خارج git.
