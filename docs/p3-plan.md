# P3 – תוכנית עבודה: CI/CD לכל ה-stack

מקור המשימה: `alonitac/OzVeruach26/tasks/p3.md`. עובדים על ענף `p3`, ובסוף PR ל-`main`.

## מצב קיים (מה כבר יש)

- `.github/workflows/deploy-registry.yaml` – deploy של registry בלבד (ssh + `git reset --hard`).
- `.github/workflows/p2-services.yml` – בדיקות weather/planner, job של postgres, job של frontend (כולל Playwright ו-`npm audit --audit-level=low`).
- `.github/workflows/registry-tests.yml` – CI של registry, `fail_under = 100`.
- Frontend: `tests/frontend.spec.ts` + `mock-services.mjs`, `playwright.config.ts`.
- לכל שירות יש `/health`.
- חסר: `pytest-xdist`, `fail_under` ב-weather/planner, deploy לכל ה-stack, שער audit לפי חומרה, בדיקות moto.

## שלבים (לפי סדר ביצוע)

### 0. הכנה
1. ענף `p3` מ-`main`.
2. מחכים עם ה-deploy עד שה-CI ירוק, כי deploy על CI אדום לא שווה כלום.

### 1. בדיקות API (registry, weather, planner) – בוצע, 100% ענפים בשלושתם
1. הוספת `pytest-xdist` ו-`pytest-cov` לכל שירות, והרצה עם `pytest -n auto --cov --cov-branch`.
2. `fail_under` ב-`pyproject.toml` של weather ו-planner, על המספר שמחזיקים בפועל. רשימת שורות חסרות ב-PR אם מתחת ל-100.
3. בידוד: כל טסט עם DB משלו (`tmp_path`) ו-cache משלו. בדיקה שהסדר לא משנה (`-p no:randomly` ואז `pytest-randomly` או `-n auto` כמה פעמים).
4. טסטים שמאמתים תוצאה (גוף התשובה, ערכים מחושבים), לא רק status code.
5. Mock למה שאי אפשר לנתק: DB מת, Open-Meteo מת, upstream מת. אסור לקרוא ל-Open-Meteo או ל-AWS מה-CI.
6. העלאת דוח HTML עם `if: always()` (`--cov-report=html`, `actions/upload-artifact`).
7. job נפרד ב-matrix לכל שירות, מקבילי.

### 2. טסטי UI (Playwright) – בוצע
1. טסט אחד של מסלול המגדל: `/` ← North block ← "Water for … minutes" או "No irrigation today".
2. ה-job רץ במקביל ל-jobs של ה-API, מתקין Chromium (`playwright install --with-deps chromium`).
3. העמוד חייב להציג תוכנית בלי Open-Meteo ו-AWS: משתמשים ב-`mock-services.mjs` הקיים.
4. העלאת `test-results/` ו-`playwright-report/` עם `if: always()`.

### 3. ביקורת תלויות (audit) – בוצע
1. Frontend: `npm audit --audit-level=critical`.
2. סקריפט שער לפייתון (למשל `scripts/audit_gate.py`): מריץ `uv audit --locked --output-format json`, נכשל רק על critical (תווית GHSA או CVSS ≥ 9.0), מדפיס את השאר ויוצא 0.
3. טסטים לשער עם fixtures של דוחות (לא חבילות): critical ← exit≠0, high ← exit 0, הדוח האמיתי ← exit 0. אחד לשירות פייתון ואחד ל-frontend. לא נוגעים ב-`uv.lock` / `package-lock.json`.
4. מחליפים את `npm audit --audit-level=low` ו-`uv audit` הקיימים בשער החדש.

### 4. Deploy לכל ה-stack – נכתב, לא הורץ מול EC2 (ראו docs/p3-deploy.md)
1. סקריפט `deploy/deploy.sh` (idempotent): מותקן על מכונה ריקה וגם על מכונה שעברה 20 deploys.
   - התקנת git, `uv`, Node, Docker אם חסרים.
   - clone/fetch ו-`git checkout ${{ github.sha }}` (לא `main`), כדי ש-re-run של deploy ישן יחזיר commit ישן.
   - PostgreSQL: קונטיינר `postgres` רשמי, named volume, סיסמה מ-Actions secret.
   - `.env` נכתב מאפס לכל שירות בכל הרצה; כתובות בין שירותים ל-`127.0.0.1`; `AWS_S3_BUCKET` ו-`AWS_REGION` בלי מפתחות (role של EC2).
   - systemd units לארבעת השירותים, `systemctl enable` + `restart`.
   - Frontend: `npm ci && npm run build` פעם אחת, ואז `npm run start` על 3000.
   - אחרי restart: polling על `/health` של כל שירות, עם timeout. אם לא עונה ← ה-job נכשל.
2. ה-workflow `deploy.yml`: `on: push: main`, `needs` על ה-CI, `concurrency` כדי למנוע deploy מקביל, וגם `workflow_dispatch`/re-run.
3. מחיקת `deploy-registry.yaml`.
4. Secrets שצריך להגדיר ב-GitHub: `EC2_HOST`, `EC2_SSH_KEY`, `POSTGRES_PASSWORD`, `AWS_S3_BUCKET`, `AWS_REGION`.
5. תיעוד ב-`docs/` של פתיחת פורט 3000 בלבד ב-security group.

### 5. הדגמה (ידנית, מול ה-EC2 שלך)
1. merge של deploy ששובר שירות ← הריצה נכשלת בגלל `/health`.
2. re-run של ה-deploy הירוק האחרון ← המכונה על ה-commit הישן וה-`/health` עובר.
3. פתיחת `http://<elastic-ip>:3000` וקריאת התוכנית של North block. צילומי מסך ל-PR.

### 6. בונוס – תמונות עם moto – חסום: פיצ'ר התמונות לא קיים בריפו
1. `moto` בתלויות dev של registry.
2. fixture שמגדיר משתני סביבה מזויפים (`AWS_ACCESS_KEY_ID=testing` וכו') ו-`AWS_CONFIG_FILE`/`AWS_SHARED_CREDENTIALS_FILE` לקובץ ריק, כדי ש-`~/.aws/credentials` לא ישפיע.
3. שימוש ב-`mock_aws` ויצירת ה-client אחרי הפעלת ה-mock (לשים לב לרגע קריאת ה-settings ויצירת ה-boto3 client).
4. בדיקות: העלאה ← בדיקת האובייקט והמפתח ב-bucket המזויף; plot לא קיים; קובץ לא תקין; S3 למטה (ClientError/endpoint מת, ב-mock).
5. להכין תשובה: מה הטסט מוכיח, ומה עדיין יכול להישבר בפרודקשן (IAM role, מדיניות bucket, region, גודל קבצים אמיתי).

### 7. סגירה
1. הרצה מקומית: registry/weather/planner pytest, frontend lint+build+test, `npm audit`.
2. PR ל-`main` כ-draft: שורות חסרות בכיסוי, קישורי הרצות, תשובות לשאלות המשימה.
3. merge רק כש-Actions ירוק.

## סדר מומלץ
בדיקות API ← audit ← Playwright ← deploy ← הדגמה ← בונוס ← PR.

## שאלות פתוחות
- האם ה-EC2 וה-Elastic IP כבר קיימים, ויש לך גישת SSH ל-secrets?
- האם לעשות גם את הבונוס?

## אחרי P3 – שאר הקורס (על סמך המדריכים עצמם)

סדר מומלץ: Docker (בוצע) ← RAGFlow ← LangGraph `agent-service` ← Langfuse ← MCP.

### A. Docker containers (מדריך 23)
- תרגיל: בדיקות DB של ה-registry, גם על SQLite וגם על PostgreSQL (`postgres:17` עם `--tmpfs` על פורט 5433).
- דרוש: שכבת גישה לנתונים במודול אחד (היום השאילתות יושבות בתוך ה-handlers ב-`plots.py` ו-`farms.py`), fixture בשם `session`, `tests/test_db.py` ו-100% ענפים.
- עוד: לא לשנות קוד כדי שטסט יעבור; באג שנמצא ← לעצור ולדווח. ה-job `postgres` ב-CI כבר קיים ואפשר להרחיב אותו.

### B. Mid-project (`tasks/mid_project.md`) – דולג: כבר בוצע בפרויקט נפרד (just4park)
- Part 1: `docs/spec.md`, עד 4 עמודים: עסק, פתרון, זרימת משתמש, ארכיטקטורה, FR/NFR, מודל נתונים, ארכיטקטורת ענן ב-AWS, תוכנית בדיקות. PR ל-`main`, ולא מתחילים במימוש לפני אישור.
- Part 2: לפחות 2 שירותים על HTTP, שגיאות מובנות, בדיקות עם mocks, CI ו-CD ל-EC2, פיצ'ר AI עם Langfuse, UI בסיסי, ענפים ו-PR מהיום הראשון.
- שימו לב: התאריכים במשימה (02-12, 12-12 ו-15-12-2026) כבר עברו ביחס להיום (21-12-2026). כדאי לברר עם הצוות אם יש הארכה.
- צריך פרויקט שהוא לא עותק של AgroPilot. זו החלטה שלך, ולא משהו שאפשר לקבל ממני כברירת מחדל.

### C. RAGFlow (מדריך 19): runbook ב-`docs/ragflow.md`, לא הורץ (דורש מכונה של 16GB ומפתח Bedrock ממך)
- דורש מכונה עם 4 ליבות, 16GB RAM פנויים ו-50GB דיסק. ה-EC2 הנוכחי לא יספיק, ולכן אין להריץ אותו עליו.
- שלבים: `git clone` של ragflow ו-`git checkout v1.0.0-rc2`, `docker compose up -d`, התחברות ב-`http://<ip>`, חיבור Bedrock (מפתח API באזור `us-east-1`; מודלים `amazon.nova-pro-v1:0` ו-`amazon.titan-embed-text-v2:0`).
- אחר כך: העלאת מסמכי FAO-56 ופתקי `agropilot-notes/`, בדיקת ה-chunks, בדיקת retrieval והקמת chat assistant.
- דרוש מפתח Bedrock ממך. אני לא אבקש אותו בצ'אט, וצריך לשמור אותו כסוד ולא בקוד.

### D. סוכן LangGraph – `services/agent-service` (מדריך 20)
- ארבעה שלבים במדריך: (1) סוכן שקורא את התוכנית, (2) החלפת emitter עם אישור אנושי, (3) התאמת תוכנית עם זיכרון ארוך טווח, (4) triage והעברה לאגרונום אנושי.
- תרגילים: PostgresSaver במסד `agent`, שירות FastAPI על פורט 8003 עם כותרת `X-Farm-Id` ועמוד צ'אט ב-frontend, בדיקות לגרף בלי מודל (`after_triage`, `after_agent`, אישור `change_emitter`, `plot_id` זר נדחה, התאמה של 50% נדחית).
- ה-deploy יצטרך להוסיף את השירות הרביעי (יחידת systemd ו-`/health`) ובסיס נתונים נוסף.

### E. Langfuse (מדריך 21)
- שירות נפרד עם `docker compose` (Postgres, ClickHouse, Redis, MinIO): לא בתוך הריפו, ולא על אותה מכונה כמו RAGFlow בלי להזיז פורטים.
- אחרי שמקימים פרויקט `agropilot` ומקבלים מפתחות, מוסיפים אותם ל-`.env` של `agent-service`: `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_HOST`, `LANGFUSE_TRACING_ENVIRONMENT`. המפתח הסודי נשמר רק כסוד.
- instrumentation: session = `thread_id`, user = החווה, ו-tags.

### F. MCP (מדריך 22): נכתב, לא נבדק מול שרתים אמיתיים (`.mcp.json`, `docs/mcp.md`)
- `.mcp.json` בשורש הריפו: GitHub (HTTP עם `headersHelper` שמבוסס על `gh auth token`) ו-AWS (stdio דרך `uvx mcp-proxy-for-aws`).
- אפשרות מתקדמת: לחשוף את AgroPilot עצמו כ-MCP server, או לחבר את סוכן LangGraph לשרתי MCP.

## דברים שחוסמים אותי כרגע
- אין לי EC2, Docker או מפתחות AWS/Bedrock בסביבה הזו: את ההרצה האמיתית אתה עושה, ואני כותב ובודק מה שאפשר מקומית.
