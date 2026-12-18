import { NextRequest, NextResponse } from "next/server";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

type Context = { params: Promise<{ path: string[] }> };

const localHosts = new Set(["127.0.0.1:3000", "localhost:3000"]);
const allowedOrigins = new Set(["http://127.0.0.1:3000", "http://localhost:3000"]);

async function proxy(request: NextRequest, context: Context) {
  if (!localHosts.has(request.headers.get("host") ?? "")) {
    return NextResponse.json({ detail: "Local access only" }, { status: 403 });
  }
  const { path } = await context.params;
  const route = path.join("/");
  const isPost = request.method === "POST";
  const jobPath = path[0] === "jobs" && /^[a-zA-Z0-9:_-]+$/.test(path[1] ?? "");
  const allowed = isPost
    ? ["jobs", "ai/queue", "ai/task", "ai/task/stop", "import/mail", "tracker/import", "sources/jobicy", "scheduler/start", "scheduler/stop", "scheduler/settings", "outgoing/send"].includes(route) ||
      ((path.length === 3 || (path.length === 4 && ["classify","draft"].includes(path[3])) || (path.length === 5 && path[3] === "draft" && path[4] === "save")) && path[0] === "tracker" && path[1] === "replies" && /^[a-f0-9]{64}$/.test(path[2])) ||
      (jobPath && path.length === 3 && ["letter", "status", "description", "channel"].includes(path[2])) ||
      (jobPath && path.length === 4 && ((path[2] === "package" && path[3] === "send") || (path[2] === "form" && path[3] === "applied") || (path[2] === "channel" && path[3] === "discover")))
    : ["resumes", "tracker", "tracker/analytics", "health", "jobs", "stats", "sources/jobicy", "ai/queue", "ai/task", "scheduler", "scheduler/runs", "scheduler/settings", "outgoing", "sources/quality", "leads"].includes(route) ||
      (jobPath && (path.length === 2 || (path.length === 3 && ["history","package"].includes(path[2])) || (path.length === 4 && ["package","form"].includes(path[2]) && path[3] === "download")));
  if (!allowed) return NextResponse.json({ detail: "Not found" }, { status: 404 });
  let body: string | undefined;
  if (isPost) {
    if (!allowedOrigins.has(request.headers.get("origin") ?? "") ||
        !request.headers.get("content-type")?.startsWith("application/json")) {
      return NextResponse.json({ detail: "Same-origin JSON required" }, { status: 403 });
    }
    body = await request.text();
    if (body.length > (["import/mail","tracker/import"].includes(route) ? 2800100 : 200000)) {
      return NextResponse.json({ detail: "Request too large" }, { status: 413 });
    }
  }
  const target = new URL("http://127.0.0.1:8010/api/" + path.map(encodeURIComponent).join("/"));
  target.search = request.nextUrl.search;
  try {
    const response = await fetch(target, {
      method: request.method, body,
      headers: isPost ? { "Content-Type": "application/json" } : {},
      cache: "no-store", redirect: "error",
      signal: AbortSignal.timeout(route === "outgoing/send" ? 600000 : route.endsWith("/channel/discover") ? 210000 : route.endsWith("/classify") ? 380000 : route.endsWith("/draft") ? 200000 : route.endsWith("/package/send") ? 120000 : route === "ai/queue" ? 600000 : route === "sources/jobicy" ? 45000 : 15000),
    });
    if (!isPost && (route.endsWith("/package/download") || route.endsWith("/form/download")) && response.ok) {
      return new NextResponse(await response.arrayBuffer(),{status:response.status,headers:{"Content-Type":"application/zip","Content-Disposition":"attachment; filename=application.zip","Cache-Control":"no-store"}});
    }
    return new NextResponse(await response.text(), {
      status: response.status,
      headers: { "Content-Type": "application/json", "Cache-Control": "no-store" },
    });
  } catch {
    return NextResponse.json({ detail: "FastAPI недоступен или истекло время запроса. Проверьте терминал backend." }, { status: 502 });
  }
}
export const GET = proxy;
export const POST = proxy;
