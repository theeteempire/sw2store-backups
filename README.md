# SW2 Store — NRO archive (نسخة احتياطية دائمة)

مستودع النسخ الاحتياطية لكل برامج **SW2 Store** على Switch 2. كل ملف `.nro`
يُحفظ هنا كأصل (asset) داخل Release ثابت باسم `nro-archive`، ويبقى قابلًا
للتحميل **حتى لو حُذف أو حُجب الإصدار الأصلي من المستودع المصدر**.

## كيف يعمل

- `scripts/archive_nros.py` — يقرأ `catalog.json` من
  [`theeteempire/sw2store-catalog`](https://github.com/theeteempire/sw2store-catalog)،
  وينزّل كل أصل `.nro` مباشر، يتحقق من SHA-256، ثم يرفعه إلى Release `nro-archive`.
- `.github/workflows/archive.yml` — يشغّل المزامنة كل ساعة ويدويًا.
- `manifest.json` — فهرس كامل: الاسم، الإصدار، SHA-256، الحجم، رابط المصدر،
  رابط النسخة الاحتياطية، تاريخ الرفع، عدد التحميلات.
- `catalog.json` (مرآة) — نسخة من كتالوج المتجر كل روابطها تشير إلى هذا
  المستودع، تُستخدم عند تعطّل الروابط الأصلية.

## قواعد الاحتفاظ

- تُحفظ **آخر نسختين** فقط من كل تطبيق (الأحدث والأحدث قبلها).
- البرامج الكبيرة التي يتجاوز ملفها **32 MiB** لا تُؤرشف (تبقى في الكتالوج
  وتُثبَّت من مصدرها الأصلي).
- عند تجاوز سقف الحجم (افتراضيًا 2 GiB أو 400 أصل) تُحذف النسخ الأقدم
  الأقدم أولًا، ولا تُحذف إصدارات الكتالوج الحالي إلا إذا لم يبقَ غيرها.
- كل ذلك قابل للتعديل بمتغيرات البيئة في `.github/workflows/archive.yml`:
  `SW2_MAX_ASSET_BYTES`، `SW2_KEEP_VERSIONS`، `SW2_MAX_ARCHIVE_BYTES`،
  `SW2_MAX_ARCHIVE_ASSETS`.

## الاستخدام المباشر

```
https://github.com/theeteempire/sw2store-backups/releases/tag/nro-archive
```

كل أصل يُسمّى `<name>__<version>__<asset>.nro` حتى يكون الرابط ثابتًا
ومعروفًا مسبقًا. التطبيق يستطيع استخدام `backup_url` من الكتالوج كبديل عند
فشل التحميل من المصدر الأصلي.

## النطاق

Switch 2 + kaiHEN فقط. لا ألعاب ولا ROM/NSP/NCA/XCI ولا dumps، ولا `prod.keys`،
ولا BIOS، ولا محتوى NAND. الملفات هنا أدوات Homebrew منشورة علنًا برخصها الأصلية.
