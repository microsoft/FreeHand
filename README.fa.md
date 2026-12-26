<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme-header-dark.svg?v=bold-2">
    <img src="docs/assets/readme-header-light.svg?v=bold-2" alt="Freehand؛ اختیار عمل را به مدل بسپارید!" width="640">
  </picture>
</p>

<p align="center">
  <a href="https://microsoft.github.io/FreeHand/"><img alt="صفحه پروژه" src="https://img.shields.io/badge/project_page-FreeHand-FF8A2A?style=for-the-badge&labelColor=0B0B0C"></a>
  <a href="https://arxiv.org/abs/2612.02442"><img alt="arXiv" src="https://img.shields.io/badge/arXiv-2612.02442-FF4A4A?style=for-the-badge&logo=arxiv&logoColor=white&labelColor=0B0B0C"></a>
  <a href="https://pypi.org/project/freehand-ai/"><img alt="PyPI" src="https://img.shields.io/pypi/v/freehand-ai?style=for-the-badge&logo=pypi&logoColor=white&labelColor=0B0B0C&color=0E9FD8"></a>
  <a href="pyproject.toml"><img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10+-D43DD0?style=for-the-badge&logo=python&logoColor=white&labelColor=0B0B0C"></a>
  <a href="LICENSE"><img alt="مجوز MIT" src="https://img.shields.io/badge/license-MIT-3A78FF?style=for-the-badge&labelColor=0B0B0C"></a>
</p>

<p align="center"><a href="README.md">English</a> · <b>فارسی</b> · <a href="README.zh-CN.md">简体中文</a> · <a href="README.ja.md">日本語</a> · <a href="README.ko.md">한국어</a> · <a href="README.fr.md">Français</a> · <a href="README.es.md">Español</a></p>
<p align="center"><sub>این فایل ترجمهٔ فارسی README است. در صورت وجود هرگونه اختلاف، نسخهٔ انگلیسی مرجع اصلی محسوب می‌شود.</sub></p>

# Freehand

<!-- agentopt-series-line:start -->
> 🧭 **Freehand بخشی از مجموعهٔ AgentOpt است**؛ مجموعه‌ای که بخش‌های مختلف یک سامانهٔ عامل هوشمند را پوشش می‌دهد: [SkillLens](https://microsoft.github.io/SkillLens/) · [SkillOpt](https://microsoft.github.io/SkillOpt/) · [Resource2Skill](https://microsoft.github.io/Resource2Skill/) · [EnvOpt](https://microsoft.github.io/EnvOpt/) · [EvalOpt](https://microsoft.github.io/EvalOpt/) · **Freehand**. برای آشنایی بیشتر به [صفحهٔ مجموعهٔ AgentOpt](https://microsoft.github.io/SkillOpt/agentopt/) مراجعه کنید.
<!-- agentopt-series-line:end -->

<p align="center">
  <a href="https://trendshift.io/repositories/392718?utm_source=trendshift-badge&utm_medium=badge&utm_campaign=badge-trendshift-392718" target="_blank" rel="noopener noreferrer"><img src="https://trendshift.io/api/badge/trendshift/repositories/392718/daily?language=Python" alt="microsoft%2FFreeHand | Trendshift" width="250" height="55"/></a>
  <a href="https://trendshift.io/repositories/392718?utm_source=trendshift-badge&utm_medium=badge&utm_campaign=badge-trendshift-392718" target="_blank" rel="noopener noreferrer"><img src="https://trendshift.io/api/badge/trendshift/repositories/392718/weekly?language=Python" alt="microsoft%2FFreeHand | Trendshift" width="250" height="55"/></a>
</p>

**یک هارنسِ عامل هوشمند که تصمیم‌گیری را به خود مدل می‌سپارد.**

Freehand در اختیار یک مدل پیشرفته، توضیحی زمان اجرا با حدود ۲۰۰ واژه، تنها یک ابزار <code>bash</code> و کنترل مدیریت بافت (context) خودش را قرار می‌دهد. در مقایسه با Codex، Claude Code، Gemini CLI، OpenCode، Pi و DeepSeek Harness، روی پنج بنچمارک و با سه خانوادهٔ مدل، در تمام تنظیماتی که آزمایش کردیم بالاترین امتیاز و کمترین هزینه را به دست آورد و به‌طور میانگین سریع‌تر بود.

**از آن در کنار یک مدل پیشرفته استفاده کنید.** Freehand تصمیم‌ها را به مدل واگذار می‌کند؛ بنابراین زمانی بیشترین فایده را دارد که مدل بتواند تصمیم‌های خوبی بگیرد. با مدل‌های ضعیف‌تر، هارنس‌های سنتی همچنان عملکرد بهتری دارند ([نتایج](#نتایج)).

[شروع سریع](#شروع-سریع) · [مقاله](https://arxiv.org/abs/2612.02442) · [راهنمای استفاده](docs/usage.md) · [درگاه‌ها](docs/gateway.md) ·
[بنچمارک‌ها](docs/benchmarks.md) · [امنیت](docs/security.md) · [تاریخچهٔ تغییرات](CHANGELOG.md)

> نسخهٔ آلفا. **Freehand محیط ایزوله (sandbox) ندارد:** فرمان‌های مدل با سطح دسترسی شما اجرا می‌شوند و پیش از اجرا هیچ تأییدی گرفته نمی‌شود. برای اجرای کدی که به آن اعتماد ندارید از کانتینر یا ماشین مجازی استفاده کنید ([راهنما](docs/container.md)) و [مدل امنیتی](docs/security.md) را بخوانید.

<p align="center">
  <img src="docs/assets/readme-header-benchmarks.png" alt="مقایسهٔ Freehand با هارنس‌های اختصاصی ارائه‌دهندگان، OpenCode، Pi و DeepSeek Harness؛ میانگین پنج بنچمارک با GPT-6-astra و Claude Opus 5.5: بالاترین امتیاز میانگین (۶۳٫۲٪)، کمترین هزینهٔ میانگین هر وظیفه (۳٫۴۱ دلار) و کوتاه‌ترین زمان نرمال‌شدهٔ میانگین هر وظیفه (۳۱٫۷ دقیقه).">
</p>

## اخبار

- **[۲۰۲۶.۱۲]** ⭐ از همهٔ کسانی که به Freehand ستاره داده‌اند سپاسگزاریم! فهرست همهٔ آن‌ها در [صفحهٔ ستاره‌دهندگان](https://microsoft.github.io/FreeHand/stargazers/) قابل مشاهده است.
- **[۲۰۲۶.۱۲]** 📄 مقالهٔ [Freehand](https://arxiv.org/abs/2612.02442) منتشر شد و بستهٔ متن‌باز <code>freehand-ai</code> در [PyPI](https://pypi.org/project/freehand-ai/) در دسترس قرار گرفت.

## نصب

سیستم‌عامل‌های پشتیبانی‌شده: **macOS و Linux**. رابط خط فرمان و رابط وب در محیط Linux روی WSL2 نیز اجرا می‌شوند.
**پشتیبانی بومی Windows: به‌زودی.** نسخه‌های دسکتاپ برای macOS (پردازنده‌های Apple Silicon و Intel) و Linux (معماری x64) ساخته می‌شوند؛ جزئیات ساخت را در [desktop/README.md](desktop/README.md) ببینید.

در macOS یا Linux:

~~~bash
curl -LsSf https://raw.githubusercontent.com/microsoft/FreeHand/main/install.sh | sh
~~~

یا از [PyPI](https://pypi.org/project/freehand-ai/) نصب کنید (نیازمند Python 3.10 یا جدیدتر):

~~~bash
pip install freehand-ai
# یا:
uv tool install freehand-ai
~~~

اگر [uv](https://docs.astral.sh/uv/) نصب نباشد، اسکریپت ابتدا آن را نصب می‌کند و سپس Freehand را همراه با Python 3.12 اختصاصی خودش راه‌اندازی می‌کند. اگر از قبل uv دارید، دستور معادل این است:

~~~bash
uv tool install --python 3.12 git+https://github.com/microsoft/FreeHand
~~~

با اجرای <code>freehand update</code> می‌توانید نصب انجام‌شده از طریق uv tool را به‌روزرسانی کنید. برای مشارکت در توسعهٔ خود Freehand، بخش [توسعه](#توسعه) را ببینید.

## شروع سریع

### ترمینال

~~~bash
freehand login            # ورود با ChatGPT (طرح Plus یا Pro)؛ یا با کلید API: freehand login openai | anthropic
cd your/project
freehand                  # آغاز نشست تعاملی در پوشهٔ فعلی
freehand -c               # ادامهٔ آخرین نشست در همین پوشه
freehand -p "fix the failing test"   # اجرای بدون رابط تعاملی: رویدادها در stderr و خلاصهٔ نهایی در stdout
freehand web              # اجرای همان نشست‌ها در پنجرهٔ مرورگر
~~~

فهرست کامل فرمان‌ها، کلیدها، فرمان‌های اسلش و تنظیمات در [docs/usage.md](docs/usage.md) و [docs/config.md](docs/config.md) آمده است.

### برنامهٔ دسکتاپ (بتا)

<p align="center">
  <img src="docs/assets/desktop-demo.webp" width="900" alt="برنامهٔ دسکتاپ Freehand با لوگوی متحرک باز می‌شود. در پروژهٔ textkit، درخواست افزودن تابع word_count به فایل textkit.py همراه با آزمون‌ها مطرح می‌شود. GPT-6-astra کد را می‌خواند، تابع و هفت آزمون را اضافه و اجرا می‌کند و گزارش می‌دهد که هر ۱۲ آزمون موفق بوده‌اند.">
  <br>
  <sub>GPT-6-astra در برنامهٔ دسکتاپ، از لحظهٔ اجرا. ۲۲ ثانیه کار مدل با سرعت دوبرابر پخش می‌شود.</sub>
</p>

استفاده از برنامهٔ دسکتاپ اختیاری است. این برنامه فایل‌ها، تغییرات، Git و یک ترمینال را کنار گفت‌وگو قرار می‌دهد و نشست‌ها و تنظیماتش با نسخهٔ ترمینال مشترک است؛ بنابراین می‌توانید نشستی را که در یکی آغاز کرده‌اید در دیگری ادامه دهید.

نصب‌کننده‌های پیش‌نمایشِ بدون امضا (فایل‌های <code>.dmg</code> و <code>.zip</code> برای macOS با Apple Silicon و فایل‌های <code>.AppImage</code>، <code>.deb</code> و <code>.rpm</code> برای Linux) در [GitHub Releases](https://github.com/microsoft/FreeHand/releases) قرار دارند. از آنجا که نسخه‌های امضاشده و notarizeشدهٔ macOS هنوز منتشر نشده‌اند، پیش از نخستین اجرا، **Freehand.app** را به پوشهٔ **Applications** منتقل کنید و یک‌بار ویژگی قرنطینه را پاک کنید:

~~~bash
xattr -cr /Applications/Freehand.app
~~~

همچنین می‌توانید برنامه را از کد منبع بسازید (نیازمند Node نسخهٔ 22.12 یا بالاتر و نصب <code>freehand</code> طبق بخش [نصب](#نصب)):

~~~bash
git clone https://github.com/microsoft/FreeHand.git && cd FreeHand/desktop
npm install
npm run app        # ساخت desktop/dist/mac-arm64/Freehand.app؛ دستور npm start بدون ساخت، برنامه را اجرا می‌کند
~~~

از داخل برنامه یا با اجرای <code>freehand login</code> وارد حساب شوید. اطلاعات بیشتر در [desktop/README.md](desktop/README.md)، [docs/web-ui.md](docs/web-ui.md) و [docs/workbench.md](docs/workbench.md) موجود است.

## ایدهٔ اصلی

https://github.com/user-attachments/assets/ed6a45ba-9923-444d-b872-0a55e5368f16

«درس تلخ» (The Bitter Lesson) می‌گوید دانشی که به‌صورت دستی در سامانه‌های هوش مصنوعی تعبیه می‌شود، ابتدا مفید است اما در نهایت روش‌های عمومی‌تر از آن پیشی می‌گیرند. هارنس‌های رایج چیزهای زیادی را از پیش تعیین می‌کنند: پرامپت‌ها روش نزدیک‌شدن به وظیفه را تجویز می‌کنند، مجموعه‌ابزارها و زمان‌انتظارها نحوهٔ عمل را مشخص می‌کنند و فشرده‌سازی با آستانه‌ای ثابت تعیین می‌کند چه چیزی در حافظه بماند؛ همهٔ این‌ها پیش از آن اتفاق می‌افتد که مدل اصلاً وظیفه را ببیند. این تنظیمات برای مدل‌های ضعیف‌تر تکیه‌گاه‌اند، اما برای مدل‌های پیشرفته به قفس تبدیل می‌شوند. Freehand تنها از یک اصل پیروی می‌کند: **به مدل یک شِل، حافظهٔ خودش و یک ابزار سنجش بدهید و اجازه دهید باقی چیزها را خودش تصمیم بگیرد.**

<p align="center">
  <img src="docs/assets/harness-overview.png" width="900"
       alt="هارنس‌های رایج (Codex، Claude Code، Gemini CLI، DeepSeek Harness، OpenCode و Pi) دستورالعمل‌های مفصل، بیش از ۲۰ ابزار ازپیش‌تعریف‌شده، یادآوری‌های زمان اجرا و فشرده‌سازی خودکار در آستانه‌ای ثابت در اختیار مدل می‌گذارند. Freehand تنها توضیحی حدود ۲۰۰ واژه‌ای از محیط اجرا و یک ابزار bash با زمان‌انتظار قابل‌تنظیم توسط مدل ارائه می‌کند و مدل خودش تاریخچه را هرس می‌کند.">
</p>

| تصمیم | هارنس معمول | Freehand |
|---|---|---|
| چگونه به وظیفه نزدیک شود (راهبرد) | قوانین، گردش‌کارها و یادآوری‌ها در یک پرامپت سیستمی طولانی | پرامپت زمان اجرای صرفاً توصیفی، بدون قانون‌گذاری |
| از چه ابزارهایی استفاده کند (اجرا) | ده‌ها ابزار ازپیش‌طراحی‌شده | تنها یک ابزار <code>bash</code> که مدل با آن نیازهای همان وظیفه را می‌سازد |
| یک فرمان چه مدت اجرا شود (اجرا) | زمان‌انتظار و فاصلهٔ بررسی ثابت | مدل زمان‌انتظار هر فرمان را تعیین می‌کند و می‌تواند کارها را در پس‌زمینه اجرا کند |
| چه چیزی در بافت باقی بماند (حافظه) | فشرده‌سازی خودکار پس از رسیدن به آستانه‌ای ثابت | مدل بافت خودش را هنگام اجرا مدیریت می‌کند |

فشرده‌سازی خودکار همچنان به‌عنوان یک گزینه در دسترس است و به‌طور پیش‌فرض خاموش است. اگر این قابلیت را ترجیح می‌دهید، آن را در **Settings → Context** یا در فایل <code>config.json</code> فعال کنید؛ توضیحات بیشتر در [docs/config.md](docs/config.md#optional-context-compaction) آمده است.

هنگامی که این گزینه خاموش باشد، یک سازوکار پشتیبانِ نهایی فقط زمانی خلاصه‌سازی می‌کند که بافت دیگر در پنجرهٔ مدل جا نشود؛ به این ترتیب مدل‌های کوچک‌تر در همان نقطه نوبت خود را متوقف نمی‌کنند. پیاده‌سازی این بخش با اقتباس از [pi](https://github.com/badlogic/pi-mono) انجام شده است.

پیش از شروع وظیفه، مدل حدود ۰٫۳۵ هزار توکن و تنها یک ابزار می‌بیند. پس از هر نوبت نیز ابزار سنجش خودش را مشاهده می‌کند: اندازهٔ بافت، تعداد توکن‌ها (با سهم توکن‌های کش‌شده)، هزینه و زمان سپری‌شده.

بخش مخصوص مدل عمداً تا این اندازه کوچک نگه داشته شده است. در مقابل، امکاناتی که کاربر می‌بیند کامل‌اند: برنامهٔ دسکتاپ (بتا)، رابط مرورگر (<code>freehand web</code>) و رابط ترمینال، همراه با نمایش جریانی Markdown، امکان توقف، نشست‌ها و ادامهٔ آن‌ها، بازگردانی تغییرات در هر نوبت، تعویض مدل، نمایش هزینه و بافت و خروجی HTML. همچنین <code>freehand acp</code> همین عامل را از طریق ACP v1 برای ویرایشگرها و دیگر کلاینت‌های محلی در دسترس قرار می‌دهد؛ جزئیات در [docs/acp.md](docs/acp.md) است.

## نتایج

در ۱۱ تنظیم آزمایشی (پنج بنچمارک با GPT-6-astra، Claude Opus 5.5 و Gemini 4 Carbon)، Freehand در همهٔ موارد بالاترین امتیاز و کمترین هزینه را داشت و میانگین زمان انجام هر وظیفه نیز در آن کوتاه‌تر بود. در مقایسه با هارنس‌های اختصاصی ارائه‌دهندگان، امتیاز آن ۵٫۱ واحد بالاتر و هزینه‌اش ۴۵٪ کمتر بود. همچنین از OpenCode، Pi، DeepSeek Harness و mini-swe-agent که فقط از bash استفاده می‌کند پیشی گرفت. در اجرای مجددِ کنترل‌شده و هم‌زمان روی ماشین‌ها و نقاط پایانی API یکسان، هر یک از هارنس‌های دیگر ۱۷ تا ۶۲ درصد زمان بیشتری صرف کردند.

| بنچمارک | مدل | Freehand (امتیاز · هزینهٔ هر وظیفه) | هارنس اختصاصی ارائه‌دهنده (امتیاز · هزینهٔ هر وظیفه) |
|---|---|---|---|
| Terminal-Bench 4 | GPT-6-astra | **57.1%** · **$3.34** | Codex 54.6% · $6.13 |
| | Claude Opus 5.5 | **61.9%** · **$3.38** | Claude Code 54.9% · $4.91 |
| | Gemini 4 Carbon | **57.1%** · **$8.76** | Gemini CLI 49.5% · $13.72 |
| Terminal-Bench Science | GPT-6-astra | **63.8%** · **$8.54** | Codex 58.1% · $12.99 |
| | Claude Opus 5.5 | **55.2%** · **$8.16** | Claude Code 54.3% · $12.86 |
| Agents' Last Exam | GPT-6-astra | **67.5%** · **$2.06** | Codex 63.6% · $4.64 |
| | Claude Opus 5.5 | **66.5%** · **$1.20** | Claude Code 62.2% · $2.29 |
| OSWorld 2.1 | GPT-6-astra | **76.2%** · **$4.51** | Codex 68.3% · $15.33 |
| | Claude Opus 5.5 | **80.1%** · **$2.09** | Claude Code 74.9% · $4.47 |
| AutomationBench | GPT-6-astra | **49.5%** · **$0.61** | Codex 44.8% · $0.89 |
| | Claude Opus 5.5 | **54.4%** · **$0.19** | Claude Code 47.9% · $0.27 |

با مدل‌های رده‌پایین‌تر، ترتیب نتایج برعکس می‌شود. در Terminal-Bench 4، هارنس‌های اختصاصی با GPT-6 Sol (امتیاز Codex برابر ۳۴٫۹٪ در برابر ۲۹٫۲٪)، Claude Sonnet 5.5 (امتیاز Claude Code برابر ۴۱٫۶٪ در برابر ۳۴٫۹٪) و DeepSeek V4.1 Flash (امتیاز DeepSeek Harness برابر ۲۸٫۹٪ در برابر ۲۳٫۸٪) امتیاز بالاتری می‌گیرند. Freehand برای مدل‌های پیشرفته ساخته شده است؛ با مدل کوچک‌تر، ممکن است هارنس اختصاصی همان مدل انتخاب بهتری باشد.

سایر خط‌مبناها، آزمایش‌های حذف مؤلفه‌ها و تحلیل‌ها در مقاله آمده‌اند. [docs/benchmarks.md](docs/benchmarks.md) نحوهٔ اجرای بنچمارک‌ها با Freehand را توضیح می‌دهد.

## مدل‌ها و ارائه‌دهندگان

| ارائه‌دهنده | روش ورود |
|---|---|
| OpenAI (پیش‌فرض) | اجرای <code>freehand login</code> با طرح ChatGPT Plus یا Pro، یا اجرای <code>freehand login openai</code> با کلید API |
| Anthropic | اجرای <code>freehand login anthropic</code> و سپس <code>freehand --provider anthropic</code> |
| GitHub Copilot (آزمایشی) | [نصب SDK اختیاری](docs/copilot.md) و سپس اجرای <code>freehand login copilot</code> |
| Amazon Bedrock | اجرای <code>freehand login bedrock</code> (برای Claude) یا <code>freehand login bedrock-openai</code> همراه با کلید API مربوط به Bedrock و منطقهٔ جغرافیایی |
| Azure OpenAI و Claude در Microsoft Foundry | اجرای <code>freehand login azure</code> یا <code>freehand login azure-claude</code> همراه با کلید API، منبع و استقرار (deployment) |
| Google Vertex AI | اجرای <code>pip install 'freehand-ai[vertex]'</code> و <code>gcloud auth application-default login</code>؛ سپس <code>freehand login vertex</code> (برای Gemini) یا <code>freehand login vertex-claude</code> همراه با شناسهٔ پروژه |
| هر API سازگار با OpenAI Chat Completions | اجرای <code>freehand --provider openai-chat --api-base &lt;url&gt; --api-key-env &lt;VAR&gt;</code> |
| درگاهی مانند LiteLLM برای دسترسی به GPT، Claude و Gemini با یک کلید | [docs/gateway.md](docs/gateway.md) |

در یک نشستِ در حال اجرا، فرمان <code>/model</code> مدل و به‌همراه آن ارائه‌دهنده را تغییر می‌دهد.

## امنیت

Freehand ابزاری محلی است که با سطح دسترسی شما کار می‌کند. این ابزار sandbox و درخواست تأیید ندارد: مرز امنیتی Freehand را شما تعیین می‌کنید و در داخل آن، همهٔ تصمیم‌ها بر عهدهٔ مدل است.

- فرمان‌ها با هویت و سطح دسترسی شما اجرا می‌شوند و به فایل‌ها، شبکه، اطلاعات احراز هویت و متغیرهای محیطی شما دسترسی دارند.
- برای کدی که به آن اعتماد ندارید از کانتینر یا ماشین مجازی استفاده کنید: [docs/container.md](docs/container.md).
- محتوای مخزن ورودیِ غیرقابل‌اعتماد محسوب می‌شود. فایل <code>AGENTS.md</code> و مهارت‌های پروژه فقط در پوشه‌هایی بارگذاری می‌شوند که به آن‌ها اعتماد کرده‌اید.
- هیچ داده‌ای برای تله‌متری جمع‌آوری نمی‌شود. Freehand فقط با سرویس مدل و سرورهای MCP که خودتان پیکربندی کرده‌اید ارتباط برقرار می‌کند. (در رابط‌های وب و دسکتاپ، پیوندهای عمومی وب در پاسخ‌ها برای بارگذاری آیکون سایت‌ها از سرویس favicon گوگل استفاده می‌کنند؛ به [docs/security.md](docs/security.md) مراجعه کنید.)

شرح کامل مدل امنیتی، از جمله بازگردانی تغییرات، فایل‌های محلی و رابط مرورگر، در [docs/security.md](docs/security.md) آمده است. برای گزارش آسیب‌پذیری، [SECURITY.md](SECURITY.md) را ببینید.

## توسعه

~~~bash
git clone https://github.com/microsoft/FreeHand.git && cd FreeHand
uv sync --extra dev
uv run pyflakes src tests
uv run pytest -q
~~~

ساختار کد و قواعد مربوط به مشارکت و اعمال تغییرات در [CONTRIBUTING.md](CONTRIBUTING.md) و [AGENTS.md](AGENTS.md) توضیح داده شده‌اند.

<!-- agentopt-series:start -->
## 🧭 مجموعهٔ AgentOpt

Freehand بخشی از مجموعهٔ **AgentOpt** در Microsoft Research است. هر پروژه یکی از بخش‌های یک سامانهٔ عامل هوشمند را بررسی می‌کند: مهارت‌ها، محیط‌های آموزشی، ارزیابِ عملکرد یا هارنسی که عامل در آن اجرا می‌شود. پروژه‌ها بر اساس تاریخ انتشار مرتب شده‌اند.

| پروژه | عملکرد | مقاله | کد | صفحهٔ پروژه |
|---|---|---|---|---|
| SkillLens | بررسی عوامل مؤثر بر مفیدبودن مهارت‌های تولیدشده توسط مدل؛ از تجربه و استخراج تا استفاده | [arXiv](https://arxiv.org/abs/2605.23899) | [کد](https://github.com/microsoft/SkillLens) | [صفحهٔ پروژه](https://microsoft.github.io/SkillLens/) |
| SkillOpt | آموزش مهارت‌های زبانیِ قابل‌بازتولید برای عامل‌های ثابت (frozen) | [arXiv](https://arxiv.org/abs/2605.23904) | [کد](https://github.com/microsoft/SkillOpt) | [صفحهٔ پروژه](https://microsoft.github.io/SkillOpt/) |
| Resource2Skill | تبدیل آموزش‌ها و منابع تهیه‌شده توسط انسان به مهارت‌های اجرایی برای عامل‌ها | [arXiv](https://arxiv.org/abs/2606.29538) | [کد](https://github.com/microsoft/Resource2Skill) | [صفحهٔ پروژه](https://microsoft.github.io/Resource2Skill/) |
| EnvOpt | ساخت محیط‌های آموزشی موردنیاز عامل‌ها | [arXiv](https://arxiv.org/abs/2611.41901) | [کد](https://github.com/microsoft/EnvOpt) | [صفحهٔ پروژه](https://microsoft.github.io/EnvOpt/) |
| EvalOpt | تکامل ارزیاب‌ها برای وظایف باز با استفاده از بازخورد انسانی | [arXiv](https://arxiv.org/abs/2612.02431) | [کد](https://github.com/microsoft/EvalOpt) | [صفحهٔ پروژه](https://microsoft.github.io/EvalOpt/) |
| **Freehand** (همین مخزن) | هارنس عامل هوشمندی که تصمیم‌ها را به خود مدل واگذار می‌کند | [arXiv](https://arxiv.org/abs/2612.02442) | [کد](https://github.com/microsoft/FreeHand) | [صفحهٔ پروژه](https://microsoft.github.io/FreeHand/) |

پروژه‌های بیشتری از AgentOpt در راه‌اند. نمای کلی را در [صفحهٔ مجموعهٔ AgentOpt](https://microsoft.github.io/SkillOpt/agentopt/) ببینید.
<!-- agentopt-series:end -->

## مشارکت

از مشارکت‌ها و پیشنهادها استقبال می‌شود. لطفاً [CONTRIBUTING.md](CONTRIBUTING.md) را ببینید.

## ارجاع علمی

اگر Freehand در پژوهش شما مفید بود، لطفاً به مقالهٔ زیر ارجاع دهید:

~~~bibtex
@article{zeng2026freehand,
  title  = {Freehand: The Bitter Lesson Comes to Agent Harnesses},
  author = {Zeng, Zezi and Zhao, Yuke and Tian, Muzhao and Yang, Yifan and Dai, Qi and Liu, Bei and Qiu, Kai
            and Luo, Zhaoxin and Li, Ji and Fu, Rao and Castro, Carlos and Fu, Shengyu and Zhuang, Bohan
            and Zhu, Jihua and Luo, Chong},
  journal = {arXiv preprint arXiv:2612.02442},
  year   = {2026}
}
~~~

## علائم تجاری

این پروژه ممکن است شامل علائم تجاری یا نشان‌های مربوط به پروژه‌ها، محصولات یا خدمات باشد. استفادهٔ مجاز از علائم تجاری یا نشان‌های Microsoft تابع [دستورالعمل‌های علائم تجاری و برند Microsoft](https://www.microsoft.com/legal/intellectualproperty/trademarks/usage/general) است و باید از آن‌ها پیروی کند. استفاده از علائم تجاری یا نشان‌های Microsoft در نسخه‌های تغییریافتهٔ این پروژه نباید باعث سردرگمی شود یا چنین القا کند که Microsoft از آن نسخه حمایت می‌کند. هرگونه استفاده از علائم تجاری یا نشان‌های اشخاص ثالث نیز تابع سیاست‌های همان اشخاص است.

Freehand وابسته به OpenAI، Anthropic یا Google نیست و از سوی آن‌ها تأیید یا پشتیبانی نمی‌شود. ChatGPT، Codex، Claude، Claude Code، Gemini و Gemini CLI علائم تجاری صاحبان مربوطه هستند و در اینجا صرفاً برای توضیح سازگاری نام برده شده‌اند.

## مجوز

مجوز MIT. متن آن را در [LICENSE](LICENSE) ببینید.
