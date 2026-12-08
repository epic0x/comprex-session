# Benchmarks

What a clear of the context costs with a takeoff from a handoff, and with Claude Code's own
summary. Measured on real work, not on a made-up task.

## In short

> **86% less context after a clear.** 3,846 tokens after a takeoff from a handoff, against 26,616
> after Claude Code's own summary. From about 968,000 tokens: 252 times smaller.

On 118 clears of a nearly full 1M-token context:

| Median | Takeoff from a handoff | Claude Code's summary | Difference |
|---|---:|---:|---:|
| Conversation after the clear | 3,846 tokens | 26,616 tokens | **86% less** |
| How much smaller than before the clear | 252x | 35x | |
| First request after the clear, tokens read | 48,818 | 81,663 | **40% less** |
| Next 20 requests after the clear, tokens read in total | 1,731,711 | 1,969,967 | **12% less** |

A takeoff leaves the conversation at about 4,000 tokens, every time (3,136 to 4,217). Claude Code's
summary leaves 8,285 to 211,924, because it keeps a run of earlier messages beside the summary.

## What was measured

- **The data.** Every session transcript Claude Code kept on one developer's computer: 255
  transcripts, 2026-07-24 to 2026-11-30, daily work on several codebases, all on a 1M-token
  context window. 157 clears of the main conversation; the 118 that started from at least 500,000
  tokens are compared (the others are short test sessions).
- **Two groups.** 8 clears became a takeoff from a handoff. 110 used Claude Code's own summary: 87
  from before the plugin existed, and 23 from November, when a fault in the plugin (below) let the
  summary through.
- **Where the numbers come from.** Nothing is estimated. "Before" and "after" are the token counts
  Claude Code itself writes at each clear. "Tokens read" is the input of each model request as the
  API reported it: new input, cache writes and cache reads together, which is the whole context
  that request was sent.

## Results

### The size of the conversation after the clear

| | Takeoff from a handoff (8) | Claude Code's summary (110) |
|---|---:|---:|
| Context before the clear, median | 967,819 | 967,837 |
| Conversation after the clear, median | 3,846 | 26,616 |
| Lowest to highest | 3,136 to 4,217 | 8,285 to 211,924 |
| First message of the new context, characters | 11,902 | 20,020 |
| Earlier messages kept beside it, median | 0 | 7 |

Both start from the same place, a context of about 968,000 tokens. The takeoff is one message: the
handoff and two paths. The summary is longer, and Claude Code keeps recent messages next to it.

### What the next requests read

Every request sends the whole context again, so a smaller conversation is paid back on every
request that follows.

| | Takeoff from a handoff | Claude Code's summary |
|---|---:|---:|
| First request after the clear, median | 48,818 | 81,663 |
| Lowest to highest | 40,501 to 51,513 | 51,532 to 352,294 |
| Next 20 requests in total, median | 1,731,711 | 1,969,967 |
| Clears with 20 requests after them | 8 | 83 |

The first request is larger than the conversation because it also carries what no clear removes:
the system prompt, the tool definitions and the memory files, about 45,000 tokens in these
sessions. That fixed part is why "86% less conversation" becomes "40% less on the first request".

Over 20 requests the difference is 12%, about 238,000 tokens. It narrows because the agent reads
files and runs tools again after any clear, and that new work soon outweighs what the clear left.

### Did the agent lose what it knew?

Three signs of lost knowledge, counted in the 20 requests after each clear (the 8 and 83 clears
that have that many requests):

| | Takeoff from a handoff | Claude Code's summary |
|---|---:|---:|
| Clears after which the agent asked the person a question | **0 of 8** | 4 of 83 |
| Clears after which the agent searched the old transcript | 0 of 8 | 0 of 83 |
| Clears after which a file was read again | 2 of 8 | 11 of 83 |
| Files read again, average per clear | 0.63 | 0.42 |
| Files read, average per clear | 1.25 | 1.01 |

- **Questions.** After a takeoff the agent never went back to the person with a question. After a
  summary it did in 4 clears of 83. A question here is a use of the question tool; a question
  written in plain text is not counted.
- **The transcript.** A takeoff gives the agent the path of the full transcript for exact detail.
  It never needed it: the handoff was enough to go on.
- **Files read again.** A file is "read again" when the agent reads a file it had read or written
  before the clear. Both groups do it seldom, and there is no real difference at this size: 2 of 8
  against 11 of 83. Claude Code's own files (memory, handoffs) are not counted.

With eight takeoffs these are signs, not proof. They agree with daily use of the plugin: after a
takeoff the work goes on without the person repeating anything.

### November only: the same month, the same work

| Median | Takeoff from a handoff (8) | Claude Code's summary (23) | Difference |
|---|---:|---:|---:|
| Context before the clear | 967,819 | 947,338 | |
| Conversation after the clear | 3,846 | 45,567 | 92% less |
| First request after the clear | 48,818 | 116,631 | 58% less |
| Earlier messages kept beside the summary | 0 | 66 | |

### The handoff files

31 handoff files from the same period: 24 written by the agent, 7 by the fallback. Median 10,662
characters and 1,410 words; the largest is 12,817 characters. All are under the 24,000 characters a
takeoff loads, so no handoff was cut.

### The time a clear takes

| | Clears | Median seconds |
|---|---:|---:|
| Takeoff from a handoff | 8 | 50.6 |
| Claude Code's summary, written at the clear | 75 | 116.3 |
| Claude Code's summary, written ahead of time | 35 | 0.1 |

Seven of the eight takeoffs here are the fallback: the model wrote the handoff at the clear, which
took about 50 seconds. A summary Claude Code had already written ahead of time installs at once. A
handoff the agent wrote in its own turn is also ready before the clear; this data has one such
takeoff, and it took 0.1 seconds.

## What the benchmark found in the plugin

The numbers showed a fault in versions up to 0.1.1, fixed in 0.1.2.

- **Seen.** In 23 clears the agent had written its handoff, and the context was still cleared to
  Claude Code's own summary. The handoff file was on disk and was not used. Only clears that Claude
  Code started itself became takeoffs.
- **Cause.** The plugin started the clear with its own compaction call. A plugin's own call does
  not pass through that plugin's hooks, so the takeoff never ran, and Claude Code installed a
  summary it had written ahead of time. The plugin's state was then never reset, so each later
  turn started one more compaction.
- **Fix.** The plugin now clears with the `/compact` command, which does reach its hook; no summary
  is written ahead of time for the main conversation; and one handoff starts at most one clear.
- **Checked.** Two new tests, and a run of the command path in a real headless session, where the
  compaction reached the hook. Not yet seen in a long interactive session at the trigger.

So the takeoff numbers above come from the fallback path and one early clear. The agent-written
path should now give the same small context, with no wait at the clear.

## What this does not show

- **Not a controlled test.** The two groups are different sessions and different tasks. The size of
  the conversation after a clear depends little on the task; the 20-request totals depend on it a
  lot.
- **A small group.** Eight takeoffs. The ranges are given so you can judge the spread.
- **One computer, one way of working,** and a 1M-token window. On a 200,000-token window the fixed
  45,000 tokens are a larger share, so the saving per request will be a smaller share.
- **Quality is measured by signs only.** Questions asked, transcript searches and files read again
  are counted above. Whether an answer after the clear was right is not counted; that needs the
  same task run twice, once each way.
- **Money.** Multiply the tokens by your model's price. Most of what a request reads after the
  first one is billed at the cache-read price, so the saving in money is smaller than a count of
  tokens at the full input price would suggest.

## Run it on your own sessions

```bash
node bench/benchmark.mjs                      # a Markdown report
node bench/benchmark.mjs --json               # the same numbers as JSON
node bench/benchmark.mjs --since 2026-11-01   # only clears from that day on
node bench/benchmark.mjs --min-before 100000  # for a 200,000-token window
node bench/benchmark.mjs --requests 50        # add up more requests after each clear
```

Node 18 or later, no packages. It reads `~/.claude/projects` and `~/.claude/handoffs`, prints
numbers only (no text of a session, a summary or a handoff), and sends nothing anywhere. If you run
it, please open an issue with your table.
