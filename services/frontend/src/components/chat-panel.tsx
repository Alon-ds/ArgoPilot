"use client";
import { useRef, useState, useTransition } from "react";
import { usePathname } from "next/navigation";
import { confirmChatAction, sendChatAction } from "@/app/actions";
import type { ChatReply, PendingActions } from "@/lib/services";

type Line = { role: "user" | "assistant"; text: string };

function describe(action: NonNullable<PendingActions>[number]): string {
  const { tool, arguments: args } = action;
  if (tool === "change_emitter") return `Change the emitter of plot ${String(args.plot_id)} to ${String(args.emitter_id)}`;
  if (tool === "adjust_plan") return `Water plot ${String(args.plot_id)} ${Number(args.percent) >= 0 ? "more" : "less"} by ${Math.abs(Number(args.percent))}% from now on`;
  return tool;
}

export function ChatPanel({ farmId, initialThreadId, initialMessages, initialPending }: {
  farmId: string; initialThreadId?: string; initialMessages: Line[]; initialPending: PendingActions;
}) {
  const pathname = usePathname();
  const [lines, setLines] = useState<Line[]>(initialMessages);
  const [threadId, setThreadId] = useState(initialThreadId);
  const [pending, setPending] = useState<PendingActions>(initialPending);
  const [error, setError] = useState<string | null>(null);
  const [busy, startTransition] = useTransition();
  const input = useRef<HTMLTextAreaElement>(null);

  function apply(reply: ChatReply) {
    setThreadId(reply.thread_id);
    setPending(reply.pending);
    if (reply.reply) setLines((current) => [...current, { role: "assistant", text: reply.reply as string }]);
    // Keep the conversation in the address so a reload continues it.
    window.history.replaceState(null, "", `${pathname}?thread=${reply.thread_id}`);
  }

  function send(formData: FormData) {
    const message = String(formData.get("message") ?? "").trim();
    if (!message || busy || pending) return;
    setError(null);
    setLines((current) => [...current, { role: "user", text: message }]);
    if (input.current) input.current.value = "";
    startTransition(async () => {
      const result = await sendChatAction({ farmId, threadId, message });
      if (result.ok) apply(result.data); else setError(result.message);
    });
  }

  function answer(value: "yes" | "no") {
    if (!threadId) return;
    setError(null);
    startTransition(async () => {
      const result = await confirmChatAction({ farmId, threadId, answer: value });
      if (result.ok) apply(result.data); else setError(result.message);
    });
  }

  return <section className="chat" aria-label="Conversation with the field assistant">
    <ol className="chat-log" role="log" aria-live="polite">
      {lines.length === 0 && <li className="chat-empty">Try: &ldquo;How long do I water today?&rdquo;</li>}
      {lines.map((line, index) => <li key={index} className={`chat-line chat-${line.role}`}>
        <span className="chat-who">{line.role === "user" ? "You" : "Assistant"}</span><p>{line.text}</p></li>)}
      {busy && <li className="chat-line chat-assistant" aria-busy="true"><span className="chat-who">Assistant</span><p>Thinking…</p></li>}
    </ol>
    {error && <p className="chat-error" role="alert">{error}</p>}
    {pending && <div className="chat-confirm" role="group" aria-label="Confirm the change">
      <p><strong>Please confirm</strong></p>
      <ul>{pending.map((action, index) => <li key={index}>{describe(action)}</li>)}</ul>
      <div className="chat-confirm-buttons">
        <button type="button" className="chat-yes" onClick={() => answer("yes")} disabled={busy}>Yes, do it</button>
        <button type="button" className="chat-no" onClick={() => answer("no")} disabled={busy}>No, leave it</button>
      </div>
    </div>}
    <form className="chat-form" action={send}>
      <label htmlFor="chat-message">Message</label>
      <textarea id="chat-message" name="message" ref={input} rows={2} maxLength={2000} required
        disabled={Boolean(pending)} placeholder={pending ? "Answer the question above first" : "Write to the assistant"} />
      <button type="submit" disabled={busy || Boolean(pending)}>Send</button>
    </form>
  </section>;
}
