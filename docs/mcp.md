# MCP servers for this repository

`.mcp.json` at the repo root gives Claude Code two servers. It holds **no secrets**: both take their credentials
from your own machine at run time.

| Server | How it connects | Credentials |
|---|---|---|
| `github` | HTTP, `https://api.githubcopilot.com/mcp/` | `headersHelper` runs `gh auth token`, so run `gh auth login` once. The token is never written to a file. |
| `aws` | stdio, `uvx mcp-proxy-for-aws@latest` signs requests to the AWS MCP endpoint | the normal AWS chain: `~/.aws/credentials` or SSO. Never access keys in the repo. |

## Use

```bash
gh auth login
aws configure sso        # or any profile that boto3 can find
claude                   # approve the project servers when asked; /mcp lists them
```

Try: "list the open pull requests of this repo" (github) and "which S3 buckets exist in my account" (aws).

## Limits

- I could not run either server in the cloud session that wrote this (no `gh` login of yours, no AWS credentials, and
  the proxy blocks the endpoints), so the config is checked as valid JSON only. If `/mcp` shows a server as failed,
  its error line says why.
- The AWS endpoint region is `us-east-1`. Change both the URL and `AWS_REGION` if your account works elsewhere.
- The agent-service does not call MCP servers. Giving the LangGraph agent MCP tools is a separate, optional step.
