# DocMind V1 UI design proposal

The proposed direction is a light research workspace with a neutral canvas, readable document and source text, and a teal primary action. Owner approval is required before implementation. This specification defines layouts and states using labels and placeholders. Runtime and benchmark values come from verified API responses.

## Workspace layouts

```text
Wide workspace with evidence open
┌──────────────────────────────────────────────────────────────────────────────┐
│ DocMind     Chat   Documents                         Anonymous session ▾      │
├──────────────────┬────────────────────────────────────┬──────────────────────┤
│ Conversations    │ Conversation title                 │ Evidence         [×] │
│ New conversation │ Scope: selected ready PDFs         │ Filename             │
│ List of chats    │                                    │ Page and source      │
│                  │ Visitor question                   │                      │
│ Documents        │ Retrieved passages or answer       │ Passage excerpt      │
│ Add PDFs         │ Sources                            │                      │
│ Selection       │ Query metrics ▾                    │ Download PDF         │
│ File rows        │                                    │                      │
│                  │ Question composer       Send / Stop │                      │
└──────────────────┴────────────────────────────────────┴──────────────────────┘

Narrow workspace
┌──────────────────────────────────┐
│ [Menu] DocMind         Session ▾ │
│ Conversation title                │
│ [Documents and scope]             │
│ History → turn → sources, metrics │
│                                  │
│ Question composer      Send/Stop  │
└──────────────────────────────────┘
Menu, documents and evidence open in separate panels.
```

| Width | Layout and behavior |
| --- | --- |
| Below 768 px | Single conversation column. Navigation/documents and evidence use separate overlay panels or the full-width documents route. One overlay at a time. Session status can use a compact button with an accessible full label. |
| 768–1199 px | Persistent left rail around 248 px, flexible chat and on-demand evidence overlay. At larger text sizes, collapse the rail before the composer or text becomes cramped. |
| 1200 px and above | Left rail 256 px and optional evidence panel 320 px. Chat uses remaining width, with a readable text measure of about 70 characters. Closing evidence gives space back to chat. |

Keep the page navigation and conversation title visible. Use one primary conversation scroll region. The composer remains visible at the bottom where viewport and keyboard permit, with safe-area inset. Preserve reading position when older content is inserted or a response finishes. Offer **Jump to latest** when appropriate. Avoid moving focus or scrolling someone away from a source they are reading.

## Components and interaction states

| Component | Design |
| --- | --- |
| Session status | Header control with anonymous status. The disclosure shows the active expiry estimate, explicit **End session**, and safe error or loading copy. A deliberate **Start anonymous session** action appears on the entry shell when no active session can be restored. An expired session locks interaction and offers **Start new session**. Warn near expiry without announcing every clock tick. |
| Conversations | First item is **New conversation**. Each named conversation has current-route styling and native navigation semantics. Rename or delete through labelled actions and a confirmation for deletion. A blank workspace shows how to start a conversation or add PDFs. |
| Document library | **Add PDFs** opens a labelled multi-file picker. Drag and drop can supplement it. Rows show filename, size, text status and available actions. Name and status wrap. Ready rows offer a selection checkbox. Eligible rows offer indexing and deletion controls as appropriate. |
| Upload and processing | Show queued, uploading, awaiting indexing, indexing, ready, retryable error and cleanup-pending states. Show why a specific PDF failed and retain other accepted rows from a mixed batch. Use an indeterminate progress indicator for work without numeric progress. When delivery fails, present **Check document status** so the user can reconcile before retrying. |
| Selection summary | Always visible above the composer, with document count and entry to edit the ordered set. Show saved scope during editing and indicate when a change is being saved. Empty or ineligible selections show the required action and disable Send. Late server scope errors bring focus to the affected scope feedback only when it helps recovery. |
| Composer | Visible label, multiline field, character limit guidance and Send button. Use an explicit button and optional Ctrl/Command+Enter shortcut so Enter remains available for new lines and IME composition is respected. Replace Send with Stop during the active attempt. Keep the draft after a recoverable failure. |
| Query turn | Distinguish the visitor question, ranked retrieved passages and validated generated response. Mark pending results before terminal completion. Provide **Retry** or **Check conversation** for interrupted and uncertain results. If insufficient evidence is reported, show that state without implying the PDFs lack all relevant content. |
| Citations | Compact labeled controls in source order. Each opens filename, one-based page and available excerpt. The evidence inspector supplies a separate authorized attachment action when available. Show a deleted or unavailable source plainly and preserve the available quotation. Live metadata may be richer than restored history. |
| Query metrics | Collapsed by default per eligible turn. On expansion show loading, unavailable or measurement rows with units and method labels. Group retrieval and context, provider output and delivery, total, evidence counts and tokens. Numeric zero remains visible. Distinguish local exact, provider exact and estimated counts. Explain that provider first output and first result delivery are separate durations. |

Use inline status near the affected control. A list with no documents or conversations receives a direct action, while a failed list load receives a retry. Show unavailable operations when deployment capabilities are absent. For quota rejections, identify the constraint and offer the relevant management action. For temporary contention, show retry guidance where provided. Never imply a cancellation, session revocation, deletion, or retry completed until the relevant operation is observed or reconciled.

## Anonymous research dashboard

```text
Research analytics
[Sealed week preset ▾]   Week bounds (UTC)   Aggregation cutoff (UTC)

Operational overview
Query and document volumes | Completion, failure, cancellation, abstention
Latency, token, evidence and admission distributions
Distinct sealed-week median intervals

Approved benchmarks
Dataset version | V1 and evaluator version | Split | Metric | Denominator

V1 versus V2
Active V1 pipeline | V2 results unavailable
```

Use a two-column grid when available and stacked panels on narrow screens. Begin with accessible metric and bucket tables. Keep explanatory copy near its denominator or measurement unit. Label benchmark methodology, distinguish calibration and held-out, and put approved deterministic benchmarks in a separate section. Keep real-model answer quality unavailable. Use only the four predefined sealed week presets. Use the payload's UTC dates, sample ranges and supported percentile intervals.

| Value state | Presentation |
| --- | --- |
| Loading | Stable placeholders with a single accessible loading status. |
| Empty | Explain that the chosen sealed period or approved benchmark set has no recorded data. |
| Disabled | Research storage is disabled in this deployment. |
| Unavailable | Use an em dash with an accessible **Unavailable** label. If the store or connection fails, offer retry without fabricating a previously seen value. |
| Suppressed | Label **Suppressed** and explain the cohort policy in the affected panel. Do not show zero or offer data export and drill-down. |
| Supported interval | Display both bounds. Retain an open-ended upper bound where supplied. Include sample range, denominator and units. |
| Measured zero | Display **0** with the supplied unit or ratio, separately from missing or withheld data. |

The owner approved one login-free dashboard at `/analytics`. Its navigation is visible in the anonymous workspace. The dashboard distinguishes disabled adapter, disabled research storage, empty results, suppression, unsupported measurements and temporary failures. Use accessible tables beside charts. A comparison requires compatible approved datasets and evaluation configurations. V2 remains unavailable until approved results exist. Production data comes exclusively from the explicitly enabled local adapter.

These response excerpts illustrate empty measurements and suppressed data without supplying numeric results.

```json
{
  "mode": "retrieval",
  "generation_ms": null,
  "prompt_tokens": null,
  "output_tokens": null
}
```

```json
{
  "metric": "query_failure",
  "unit": "fraction",
  "status": "suppressed",
  "numerator": null,
  "denominator": null,
  "fraction": null
}
```

## Proposed design tokens

| Token | Value and use |
| --- | --- |
| Canvas and surface | `#F4F6F8` canvas, `#FFFFFF` panels and message surfaces |
| Main and secondary text | `#17263A` foreground, `#4B5B70` secondary text |
| Primary action | `#115E59` teal with white text |
| Borders and focus | `#D8E0E8` decorative separator, `#68788C` control outline on white, `#2563EB` focus with surface offset |
| Info, ready, warning, danger | `#1E4D84` on `#EAF2FB`, `#166348` on `#E8F5EC`, `#805200` on `#FFF6DF`, `#9F2433` on `#FFF1F2` |
| Typography | System sans-serif, 16 px/24 px body, 14 px/20 px label, 20 px/28 px section heading, 28 px/36 px page heading. Weight 400 for prose and 600 for headings/actions. Tabular numerals for metric cells. No external font fetch. |
| Spacing and shape | 4, 8, 12, 16, 24, 32 and 40 px spacing. Typical panel padding 16–24 px. 8 px radius for controls and 12 px for panels. Hairline separators and minimal elevation. Interactive targets aim for at least 44 by 44 CSS pixels. |

Use text and optional icons with semantic colors. The proposed primary text, secondary text and status pairs were checked numerically against their listed backgrounds. Verify all implemented variants, text sizes, focus borders, hover and disabled states during R7. Aim for WCAG 2.2 AA behavior. Support browser zoom, forced colors and reduced motion. The initial proposal defines one light palette; theme expansion requires a separately reviewed palette.

Use one main landmark, proper headings, named navigation, a skip link, labeled form controls and meaningful button names. Dialogs trap focus while open, close with Escape and return focus to their trigger. Use live announcements for completed turns, terminal errors and meaningful document status changes. Avoid announcing every stream frame, timer tick or skeleton. Ensure mobile panels remain usable with the keyboard open and at a 320 CSS-pixel viewport. For any chart added later, retain a matching readable table and provide non-color labels.

See the [frontend architecture and contract map](R7-FRONTEND-ARCHITECTURE.md) and the [R7.1 audit and acceptance plan](R71-REPORT.md).
