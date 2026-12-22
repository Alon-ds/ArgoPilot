import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { z } from "zod";
import { ChatPanel } from "@/components/chat-panel";
import { ServiceError } from "@/components/service-error";
import { getChatHistory, getFarms } from "@/lib/services";

export const metadata: Metadata = { title: "Field assistant" };

export default async function ChatPage({ params, searchParams }: {
  params: Promise<{ id: string }>; searchParams: Promise<{ thread?: string }>;
}) {
  const { id } = await params;
  const { thread } = await searchParams;
  if (!z.uuid().safeParse(id).success) notFound();
  const farms = await getFarms();
  if (!farms.ok) return <ServiceError message={farms.message} title="The assistant is unavailable" />;
  const farm = farms.data.find((item) => item.id === id);
  if (!farm) notFound();
  // Reloading the page continues the same conversation, including a question waiting for a yes.
  const history = z.uuid().safeParse(thread).success ? await getChatHistory(id, thread as string) : null;
  return <>
    <div className="page-intro"><h1>Field assistant</h1><p>{farm.name}. Ask about today&apos;s plan, or tell the assistant what changed in the field.</p>
      <Link href="/" className="back-link" prefetch={false}>‹ All farms</Link></div>
    {history && !history.ok && <ServiceError message={history.message} title="This conversation could not be loaded" />}
    <ChatPanel farmId={id}
      initialThreadId={history?.ok ? history.data.thread_id : undefined}
      initialMessages={history?.ok ? history.data.messages : []}
      initialPending={history?.ok ? history.data.pending : null} />
  </>;
}
