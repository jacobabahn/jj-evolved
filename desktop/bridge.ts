// One private JSON-lines connection per tab. Only the service holds the
// repository and the exact mutation that was reviewed.
import { createInterface } from "node:readline";
import { Repository } from "../src/repository/repository";
import { isRealRemote, pushRoute, rebaseTargets, type EvolutionEntry, type Mutation, type Operation,
  type PreparedMutation, type Remote, type Revision } from "../src/repository/model";
import { newBookmarkName } from "../src/repository/mutation";
import { external } from "./external";

export type Prepare = {
  op: "prepare"; kind: string; id: string; destination: string; description: string;
  descendants: boolean; target: string; insertBefore: string; files: string[];
  name?: string; newName?: string; remote?: string; push?: boolean; secondDescription?: string; operationId?: string;
};
type Query = { op: "query"; kind: string; id: string; limit: number; text: string };
// Unlike an open snapshot, a page of matches does not define the view's revset.
type SearchPage = { revisions: Revision[]; hasMore: boolean; revset?: never };
type External = { op: "external"; kind: "describe" | "resolve" | "split" | "squash" | "hunk";
  id: string; destination: string; files: string[] };
type Request =
  | { op: "open"; path: string; limit: number; revset: string; pin?: string }
  | { op: "poll"; snapshot: boolean }
  | { op: "search"; revset: string; text: string; keep?: string | null }
  | { op: "dismisssearch" }
  | { op: "files"; id: string }
  | { op: "diff"; id: string; files: string[]; conflicts?: boolean }
  | Query
  | External
  | Prepare
  | { op: "apply"; token: number }
  | { op: "stop" }
  | { op: "cancel" };

async function open(req: Extract<Request, { op: "open" }>) {
  // Another client may snapshot while the graph and bookmarks are read.
  // Retry that race once, without retrying errors or any mutation.
  const view = await readView(req) ?? await readView(req);
  if (!view) throw new Error("Repository changed while loading. Refresh and try again.");
  return view;
}

async function readView(req: Extract<Request, { op: "open" }>) {
  if (!Number.isSafeInteger(req.limit) || req.limit < 1) throw new Error("History limit must be a positive integer.");
  const repo = await Repository.open(req.path);
  const revset = req.revset || await repo.logRevset();
  const operationId = await repo.snapshotOperationId();
  // The graph and picker use the same ordered, structured stream. One extra
  // revision is enough to decide whether to offer another page.
  const [revisions, bookmarks] = await Promise.all([
    repo.navigationRevisions(revset, operationId, req.limit + 1), repo.bookmarks(),
  ]);
  const hasMore = revisions.length > req.limit;
  if (hasMore) revisions.pop();
  // A search hit can be millions of rows below the loaded graph. Append its
  // local context in graph order instead of increasing the limit to its rank.
  if (hasMore && req.pin && !revisions.some(r => r.commitId === req.pin)) {
    if (!/^[0-9a-f]{40,64}$/.test(req.pin)) throw new Error("Invalid revision to reveal.");
    const target = `present(${req.pin})`;
    const nearby = await repo.navigationRevisions(`(${target} | parents(${target})) & (${revset})`, operationId, 10);
    revisions.push(...nearby.filter(r => !revisions.some(row => row.commitId === r.commitId)));
  }
  if (await repo.operationId() !== operationId) return;
  const byCommit = new Map(revisions.map(r => [r.commitId, r]));
  return { repo, byCommit, operations: new Map<string, Operation>(), versions: new Map<string, EvolutionEntry>(),
    snapshot: { root: repo.root, revset, operationId, revisions, hasMore, bookmarks } };
}

type View = Awaited<ReturnType<typeof open>> & { remotes?: Remote[]; searchIndex?: Revision[] };

function find(view: View, id: string): Revision {
  const revision = view.byCommit.get(id);
  if (!revision) throw new Error("Refresh to select a current revision.");
  return revision;
}

function listedOperation(view: View, id: string) {
  const operation = view.operations.get(id);
  if (!operation) throw new Error("Open operation history and select an operation.");
  return operation;
}

// Pushes and conflict choices can address bookmark targets outside the
// visible graph. Only resolve exact IDs supplied by jj's bookmark list.
async function bookmarkTarget(view: View, id: string) {
  const loaded = view.byCommit.get(id);
  if (loaded) return loaded;
  const found = await view.repo.resolve(id, 1);
  if (found.kind !== "one" || found.revision.commitId !== id) throw new Error("Reload bookmarks to select a current target.");
  return found.revision;
}

async function query(view: View, { kind, id, limit, text }: Query) {
  const { repo, snapshot } = view;
  if ((kind === "operations" || kind === "evolution") && (!Number.isSafeInteger(limit) || limit < 1)) {
    throw new Error("History limit must be a positive integer.");
  }
  switch (kind) {
    case "operations": {
      const operations = await repo.operations(limit);
      for (const operation of operations) view.operations.set(operation.id, operation);
      return operations;
    }
    case "operation": return repo.operationDiff(listedOperation(view, id));
    case "evolution": {
      const page = await repo.evolution(find(view, id), { limit, operationId: snapshot.operationId });
      for (const entry of page.entries) view.versions.set(entry.commitId, entry);
      return page;
    }
    case "version": {
      const entry = view.versions.get(id);
      if (!entry) throw new Error("Open change evolution and select a version.");
      return repo.evolutionDiff(snapshot.operationId, entry);
    }
    case "symbols": return repo.revsetSymbols();
    case "resolve": {
      const result = await repo.resolve(text, 100, snapshot.operationId);
      if (result.kind === "one") view.byCommit.set(result.revision.commitId, result.revision);
      return result;
    }
    case "scope": return repo.rebaseScopeIds(find(view, id), snapshot.operationId);
    case "trunk": {
      const plan = await repo.trunkRebase(find(view, id));
      if (plan.kind !== "rebase") return { reason: plan.reason, blocked: plan.kind === "blocked" };
      const { revision, destination } = plan.action;
      view.byCommit.set(revision.commitId, revision);
      view.byCommit.set(destination.commitId, destination);
      return { source: revision.commitId, destination: destination.commitId };
    }
    case "remotes": {
      const revision = id ? find(view, id) : undefined;
      const [remotes, bookmarks] = await Promise.all([repo.remotes(), revision ? repo.bookmarks() : []]);
      const [preferred, inferred, suggested] = await Promise.all([
        repo.defaultPushRemote(remotes),
        revision ? repo.publishBookmarks(revision, bookmarks) : { names: [], advance: false },
        revision ? repo.generatedBookmarkName(revision) : "",
      ]);
      view.remotes = remotes;
      return { remotes, defaultRemote: preferred?.name ?? "", ...inferred, suggested };
    }
    default: throw new Error("Unsupported query.");
  }
}

async function mutation(view: View, req: Prepare): Promise<Mutation> {
  const { kind, description, files, name = "", newName = "" } = req;
  const { repo, snapshot } = view;
  switch (kind) {
    case "undo": {
      const [operation] = await repo.operations(1);
      if (!operation) throw new Error("There is no operation to undo.");
      return { kind, operation };
    }
    case "restore": return { kind, operation: listedOperation(view, req.operationId ?? "") };
    case "git-fetch-all": return { kind, remotes: view.remotes ?? await repo.remotes() };
    case "git-fetch": case "git-push": case "git-publish": case "bookmark-track": case "bookmark-untrack": {
      const remote = req.remote || (await repo.defaultPushRemote(await repo.remotes()))?.name;
      if (!remote) throw new Error("Choose a Git remote.");
      if (kind === "git-fetch") return { kind, remote };
      if (!name) throw new Error("Enter a bookmark name.");
      if (kind === "git-publish") return { kind, remote, name, revision: find(view, req.id) };
      if (kind === "git-push") {
        const route = pushRoute(name, remote, await repo.bookmarks());
        if (route.kind === "refuse") throw new Error(route.reason);
        if (route.kind === "publish") {
          return { kind: "git-publish", remote, name, revision: await bookmarkTarget(view, route.commitId) };
        }
      }
      return { kind, remote, name };
    }
    case "bookmark-delete": {
      const remotes = snapshot.bookmarks.filter(b => b.name === name && isRealRemote(b) && b.tracked && b.targets.length)
        .map(b => b.remote);
      return { kind, name, remotes, push: req.push === true };
    }
    case "bookmark-rename":
      newBookmarkName(newName);
      return { kind, name, newName };
    case "bookmark-create": case "bookmark-move":
      newBookmarkName(name);
      if (kind === "bookmark-move" && snapshot.bookmarks.some(b =>
        !b.remote && b.name === name && b.conflict && b.targets.includes(req.id))) {
        return { kind, name, revision: await bookmarkTarget(view, req.id) };
      }
      return { kind, name, revision: find(view, req.id) };
  }
  const revision = find(view, req.id);
  switch (kind) {
    case "new": return { kind, parent: revision };
    case "edit": case "abandon": return { kind, revision };
    case "absorb": return { kind, revision, files };
    case "restore-files": return { kind, revision, files, from: req.destination ? find(view, req.destination) : undefined };
    case "split": return { kind, revision, files, description, secondDescription: req.secondDescription ?? revision.description };
    case "describe": return { kind, revision, description };
    case "squash": return { kind, revision, destination: find(view, req.destination), files, description };
    case "rebase": {
      const target = rebaseTargets.find(t => t === (req.target || "onto"));
      if (!target) throw new Error("Unsupported rebase target.");
      return { kind, revision, destination: find(view, req.destination), descendants: req.descendants, target,
        insertBefore: target === "between" ? find(view, req.insertBefore) : undefined };
    }
    default: throw new Error("Unsupported action.");
  }
}

async function launch(view: View, { kind, id, destination, files }: External, signal: AbortSignal) {
  const revision = find(view, id);
  if (kind === "resolve" && !revision.conflict) throw new Error("This change has no conflicts to resolve.");
  const into = kind === "squash" ? find(view, destination) : undefined;
  if (into === revision) throw new Error("Choose another change to squash into.");
  if (!Array.isArray(files)) throw new Error("Expected a list of files.");
  if (files.length && (kind === "split" || kind === "squash")) {
    const changed = new Set((await view.repo.files(revision)).map(file => file.path));
    if (files.some(path => !changed.has(path))) throw new Error("Select files changed by this revision.");
  }
  await external(view.repo, kind, revision, into, files, signal);
  return true;
}

export class DesktopSession {
  private view?: Promise<View>;
  private lastOpened?: View;
  private diff?: AbortController;
  private search?: AbortController;
  private writes = Promise.resolve();
  private interrupt = new AbortController();
  private token = 0;
  private prepared?: PreparedMutation;

  // Snapshotting the working copy is a write too. A rejected command must
  // neither poison the queue nor hold up independent reads.
  private serialize<T>(work: () => Promise<T>): Promise<T> {
    const result = this.writes.then(work);
    this.writes = result.then(() => {}, () => {});
    return result;
  }

  // Capture at submission, before waiting on the write queue or local checks.
  // A later Stop must never cancel a subsequent retry.
  private write<T>(pending: Promise<View>, action: Prepare | Mutation, work: (view: View, signal?: AbortSignal) => Promise<T>) {
    const network = action.kind.startsWith("git-") || (action.kind === "bookmark-delete" && action.push);
    const signal = network ? this.interrupt.signal : undefined;
    return this.serialize(async () => {
      const view = await pending;
      if (!signal) return work(view);
      if (signal.aborted) throw new Error("Cancelled.");
      const { repo } = view;
      const stop = () => repo.cancelNetwork();
      signal.addEventListener("abort", stop);
      repo.onNetworkChange = () => { if (signal.aborted) stop(); };
      try { return await work(view, signal); }
      finally {
        repo.onNetworkChange = null;
        signal.removeEventListener("abort", stop);
      }
    });
  }

  stop() {
    this.interrupt.abort();
    this.interrupt = new AbortController();
  }

  async request(req: Request) {
    if (req.op === "dismisssearch") {
      this.search?.abort();
      return true;
    }
    // Invalidate on arrival, even if an older prepare is still running.
    if (req.op === "cancel" || req.op === "open" || req.op === "prepare" || req.op === "external") {
      ++this.token;
      this.prepared = undefined;
    }
    if (req.op === "cancel" || req.op === "stop") {
      this.stop();
      return true;
    }
    if (req.op === "open") {
      this.diff?.abort();
      this.search?.abort();
      const opening = this.view = this.serialize(() => open(req));
      try {
        const current = await opening;
        this.lastOpened = current;
        return current.snapshot;
      } catch (error) {
        // A bad filter must not invalidate the still-visible graph. Never
        // redirect reads for another repository or displace a newer open.
        if (this.view === opening) {
          this.view = this.lastOpened?.snapshot.root === req.path ? Promise.resolve(this.lastOpened) : undefined;
        }
        throw error;
      }
    }
    const pending = this.view;
    if (!pending) throw new Error("Open a Jujutsu repository first.");
    switch (req.op) {
      case "poll": return req.snapshot
        ? this.serialize(async () => (await pending).repo.snapshotOperationId())
        : (await pending).repo.operationId();
      case "query": return req.kind === "status"
        ? this.serialize(async () => (await pending).repo.status())
        : query(await pending, req);
      case "external": {
        const { signal } = this.interrupt;
        return this.serialize(async () => {
          if (signal.aborted) throw new Error("Cancelled.");
          return launch(await pending, req, signal);
        });
      }
      case "search": {
        this.search?.abort();
        const controller = this.search = new AbortController();
        try {
          const view = await pending;
          const page: SearchPage = await view.repo.search(req.revset || view.snapshot.revset, view.snapshot.operationId, req.text, controller.signal);
          if (controller.signal.aborted) throw new Error("Cancelled.");
          // Retain the first boundary of a between rebase across searches for the second. Never
          // evict a graph row or a revision registered independently by resolve or trunk.
          const index: Revision[] = [];
          for (const r of view.searchIndex ?? []) {
            if (view.byCommit.get(r.commitId) !== r) continue;
            if (r.commitId === req.keep) index.push(r);
            else view.byCommit.delete(r.commitId);
          }
          for (const r of page.revisions) {
            if (view.byCommit.has(r.commitId)) continue;
            view.byCommit.set(r.commitId, r);
            index.push(r);
          }
          view.searchIndex = index;
          return page;
        } finally {
          if (this.search === controller) this.search = undefined;
        }
      }
      case "files": {
        const view = await pending;
        return view.repo.files(find(view, req.id));
      }
      case "diff": {
        this.diff?.abort();
        const controller = this.diff = new AbortController();
        try {
          const view = await pending;
          const revision = find(view, req.id);
          const patch = req.conflicts
            ? await view.repo.conflictDiff(revision, controller.signal)
            : await view.repo.diff(revision, req.files, { signal: controller.signal });
          // A cache hit can resolve even after a replacement has arrived.
          if (controller.signal.aborted) throw new Error("Cancelled.");
          return patch;
        } finally {
          if (this.diff === controller) this.diff = undefined;
        }
      }
      case "prepare": {
        const token = this.token;
        return this.write(pending, req, async (view, signal) => {
          if (token !== this.token) throw new Error("Cancelled.");
          const prepared = await view.repo.prepare(await mutation(view, req), { revisionTrees: true });
          if (token !== this.token || signal?.aborted) throw new Error("Cancelled.");
          this.prepared = prepared;
          const { summary, trees, caution } = prepared, absorb = prepared.absorb?.overview;
          const rows = trees?.revisions;
          return { token, summary, ...(absorb && { absorb }), ...(caution ? { caution } : {}), before: rows?.before ?? [], after: rows?.after ?? [],
            moving: rows?.moving ?? [], following: rows?.following ?? [], newConflicts: trees?.newConflicts ?? prepared.absorb?.newConflicts ?? 0 };
        });
      }
      case "apply": {
        const prepared = this.prepared;
        if (!prepared || req.token !== this.token) throw new Error("Review this action again.");
        this.prepared = undefined;
        return this.write(pending, prepared.action, async ({ repo }) => await repo.apply(prepared) ?? true);
      }
      default: throw new Error("Unsupported request.");
    }
  }
}

async function reply(session: DesktopSession, line: string) {
  let requestId: number | null = null;
  try {
    const req = JSON.parse(line);
    if (!Number.isSafeInteger(req.requestId)) throw new Error("Expected a numeric requestId.");
    requestId = req.requestId;
    const result = await session.request(req);
    console.log(JSON.stringify({ requestId, result }));
  } catch (e) {
    console.log(JSON.stringify({ requestId, error: e instanceof Error ? e.message : String(e) }));
  }
}

if (import.meta.main) {
  const session = new DesktopSession();
  try {
    for await (const line of createInterface({ input: process.stdin, crlfDelay: Infinity })) {
      // Responses can arrive out of order. Keep reading so a replacement diff
      // or a cancellation can reach the session while jj is still running.
      void reply(session, line);
    }
  } finally {
    // The tab (or desktop process) went away. Let pipelined reads finish,
    // but never leave a detached editor or Git transport running.
    session.stop();
  }
}
