import Link from "next/link";
import { notFound } from "next/navigation";
import { getCase, getCaseTimeline, getCaseRef, getPredecessorRef, getRecordAnchor } from "@/lib/db";
import { RecordClockMark, RecordDate } from "@/components/RecordDate";
import { gradeOf, promoteStatus } from "@/lib/ledger";
import { Grade } from "@/components/Grade";
import { Timeline } from "@/components/Timeline";
import { MergeNote } from "@/components/MergeNote";
import { latestNote, ledgerNote } from "@/lib/merge-notes";
import { partiesOf } from "@/lib/parties";

// Live Turso per request, no build-time dependency -- same as home.
export const dynamic = "force-dynamic";

export default async function CasePage({
  params,
}: {
  params: Promise<{ case_id: string }>; // Next 15: params is a Promise
}) {
  const { case_id } = await params;
  const c = await getCase(case_id);
  if (!c) notFound();
  const [items, clock] = await Promise.all([getCaseTimeline(case_id), getRecordAnchor()]);
  // The tracker's reading of the case is a standing fact, not an event, so it sits in
  // the header rather than dated into the docket -- where, on 29 of 52 cases, it also
  // repeated itself up to five times. See lib/ledger.promoteStatus.
  const { status, ledger } = promoteStatus(items);
  // The supersession link, both directions -- court + docket only, no timeline loaded.
  // Timelines stay separate: folding the district items into the appeal would misdate it.
  const successor = c.superseded_by ? await getCaseRef(c.superseded_by) : null;
  const predecessor = await getPredecessorRef(case_id);
  // The caption the heading shows, split: never the stored columns (lib/parties.ts).
  const parties = partiesOf(c.caption);

  return (
    <main className="mx-auto max-w-4xl px-6 py-12">
      <RecordClockMark iso={clock} />
      <Link href="/" className="text-sm text-neutral-400 hover:underline">
        ← psephos
      </Link>

      <header className="mt-6">
        <div className="flex items-start justify-between gap-3">
          <h1 className="min-w-0 text-2xl font-semibold tracking-tight">{c.caption}</h1>
          <div className="flex shrink-0 flex-wrap justify-end gap-1.5">
            {c.category && (
              <span className="rounded border border-neutral-700 bg-neutral-800 px-2 py-0.5 text-xs text-neutral-300">
                {c.category}
              </span>
            )}
            {c.status && (
              <span className="rounded border border-neutral-700 bg-neutral-800 px-2 py-0.5 text-xs text-neutral-300">
                {c.status}
              </span>
            )}
          </div>
        </div>
        <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-sm text-neutral-400">
          {c.court && <span>{c.court}</span>}
          {c.docket_number && <span className="font-mono">{c.docket_number}</span>}
          {parties && (
            <span>
              {parties[0]} v. {parties[1]}
            </span>
          )}
        </div>
        <div className="mt-1 text-xs text-neutral-500">
          Filed <RecordDate value={c.filed_at} clock={clock} /> · Updated{" "}
          <RecordDate value={c.latest_entry_at} clock={clock} />
          <MergeNote text={latestNote(case_id)} className="mt-0.5 block" />
        </div>
        {c.source_url && (
          <a
            href={c.source_url}
            target="_blank"
            rel="noreferrer"
            className="mt-2 inline-block text-sm text-sky-400 hover:underline"
          >
            View docket ↗
          </a>
        )}
        {(successor || predecessor) && (
          <div className="mt-2 flex flex-col gap-1">
            {successor && (
              <Link
                href={`/case/${successor.case_id}`}
                className="text-sm text-sky-400 hover:underline"
              >
                Continued as → {successor.court} {successor.docket_number}
              </Link>
            )}
            {predecessor && (
              <Link
                href={`/case/${predecessor.case_id}`}
                className="text-sm text-sky-400 hover:underline"
              >
                ← Continues {predecessor.court} {predecessor.docket_number}
              </Link>
            )}
          </div>
        )}
      </header>

      {status && (
        <div className="mt-4 rounded-r border-l-2 border-neutral-600 bg-neutral-900/60 px-3 py-2">
          <div className="flex items-baseline gap-2">
            <span className="text-sm text-neutral-300">{status.title}</span>
            <Grade grade={gradeOf(status)} dense />
          </div>
          {status.summary && (
            <p className="mt-1 text-[0.82rem] leading-relaxed text-neutral-400">
              {status.summary}
            </p>
          )}
        </div>
      )}

      <section className="mt-8">
        <h2 className="mb-3 flex items-baseline gap-2 text-lg font-semibold tracking-tight">
          Docket
          <span className="text-sm font-normal text-neutral-500">
            <span className="tabular-nums">{ledger.length}</span> entries · each row expands
          </span>
        </h2>
        {ledgerNote(case_id) && (
          <p className="-mt-2 mb-3">
            <MergeNote text={ledgerNote(case_id)} />
          </p>
        )}
        <Timeline items={ledger} clock={clock} />
      </section>
    </main>
  );
}
