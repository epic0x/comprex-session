export type HandoffState = {
  /** The session's transcript JSONL (only the classic hooks carry it). */
  transcriptPath: string
  /** Tokens at which auto-compaction runs, read once; 0 = not read yet. */
  threshold: number
  /** The agent was asked to hand off in this context generation. */
  asked: boolean
  /** Where the asked handoff must be written; '' when none is pending. */
  pendingPath: string
  /** The pending handoff was written: compact into it at the turn's end. */
  ready: boolean
  /** The compaction for that handoff was started: never start a second one for it. */
  clearing: boolean
  /** The ask waits for the running turn to end (never queued behind it). */
  due: boolean
  /** The context's percent when the ask was due, for its text. */
  percent: number | null
  /** A main-thread turn is running. */
  inTurn: boolean
}

declare module 'claude-code' {
  interface PluginState {
    handoff: { s: HandoffState }
  }
}
