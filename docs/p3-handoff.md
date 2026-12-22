# P3 – רקע למתכנת: מה קורה ומה צריך לעשות

## מה נבנה (ב-`main`, PR #30)
- **CI/CD:** Deploy ל-EC2 בכל מיזוג ל-`main` (`.github/workflows/deploy.yml`, `deploy/deploy.sh`, יחידות systemd). Re-run של הרצה ירוקה ישנה = rollback.
- **בדיקות:** כיסוי שורות וענפים 100% ב-registry, weather, planner ו-agent. `pytest -n auto`, דוחות HTML מועלים גם בכשל, בדיקות PostgreSQL, ו-Playwright ל-UI בג'וב נפרד.
- **Audit:** נכשל רק על critical (`scripts/audit_gate.py`, עם fixtures שמוכיחים את השער). ה-check הנדרש בשם `audit` הוא ג'וב מסכם.
- **פיצ'רים:** תמונות חלקה ב-S3 (בדיקות עם moto), `agent-service` (LangGraph, פורט 8003, אישור לפני שינוי, הסלמה לאגרונום), עמוד צ'אט ב-frontend, tracing אופציונלי ל-Langfuse.
- **תיעוד:** `docs/p3-deploy.md` (runbook), `docs/mcp.md`, `docs/ragflow.md`, `docs/p3-plan.md`.

## מה ירוק ומה לא הורץ
- **ירוק:** כל 15 בדיקות ה-CI על ה-PR לפני המיזוג.
- **לא הורץ מעולם:** `deploy.sh` ויחידות ה-systemd מול EC2 אמיתי, ה-IAM role וה-bucket, Bedrock, Langfuse, RAGFlow, שרתי ה-MCP. נבדקו רק syntax ואבני בניין בבידוד.

## הכשל הנוכחי ב-Deploy
- ההרצה שהתחילה במיזוג (12:01, commit `bbe6666`) נכשלה בצעד `Install the SSH key`: `ssh-keyscan` יצא עם קוד 1. הסודות עוד לא היו מוגדרים אז.
- אחר כך הורצה שוב ידנית, אבל לא ראיתי את הלוג של ההרצה הזו.
- נוסף branch עם תיקון: בדיקה מוקדמת שמציינת איזה סוד חסר, ושגיאה ברורה כש-`EC2_HOST` לא עונה על פורט 22. הוא עדיין לא מוזג.

## סודות והגדרות
Settings ← Secrets and variables ← Actions:

| סוד | ערך |
|---|---|
| `EC2_HOST` | ה-IP או ה-hostname בלבד, בלי `ubuntu@` ובלי `http://` |
| `EC2_SSH_KEY` | המפתח הפרטי המלא של המשתמש `ubuntu` |
| `POSTGRES_PASSWORD` | סיסמה חזקה חדשה |
| `AWS_S3_BUCKET`, `AWS_REGION` | שם ה-bucket והאזור (למשל `us-east-1`) |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_HOST` | אופציונלי; ריק = tracing כבוי |

ב-AWS: קבוצת אבטחה עם פורט 22 (ל-runners של GitHub) ופורט 3000 בלבד; instance profile `agropilot-registry` עם S3 ל-bucket ו-`bedrock:InvokeModel` ל-`amazon.nova-pro-v1:0` (והמודל מופעל בחשבון). אסור להכניס מפתחות AWS לקוד או לקבצי `.env`.

## מה לעשות, לפי סדר
1. להגדיר את הסודות ואת ה-AWS לפי הטבלה.
2. למזג את תיקון ה-Deploy (או להריץ ישר), ואז Actions ← Deploy ← Run workflow על `main`.
3. אם נכשל: לפתוח את הצעד שנכשל ולשלוח את שורת `##[error]` ומעליה. כשל שמגיע מהסקריפט ב-EC2: `journalctl -u agropilot-<שירות> -n 50`.
4. כשירוק: לפתוח `http://<ip>:3000` ולבדוק רשימת חוות, תוכנית השקיה וצ'אט.
5. להריץ את ה-demo לפי `docs/p3-deploy.md`: deploy שני על מכונה ישנה, שבירה מכוונת, rollback.
6. אחרי כן, לפי הצורך: Langfuse (`docs/p3-plan.md`), RAGFlow (`docs/ragflow.md`, מכונה נפרדת של 16 GB), שרתי MCP (`docs/mcp.md`).
