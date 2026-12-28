# Groww Weekly Pulse — Problem Statement

## 1. Overview

**Product:** Groww (Stocks, Mutual Funds, IPO) — mobile app
**Play Store listing:** <https://play.google.com/store/apps/details?id=com.nextbillion.groww&hl=en_IN> (package `com.nextbillion.groww`)
**App Store listing:** <https://apps.apple.com/in/app/groww-stocks-mutual-fund-ipo/id1404871703> (app ID `1404871703`, India storefront)

**Goal:** Turn raw mobile-store feedback into a **weekly pulse** the team can scan in minutes, covering:

- **What users care about** (themes)
- **What they actually said** (verbatim quotes)
- **What to do next** (action ideas)

Reviews are already public. The job is to **aggregate, theme, summarize, and deliver** that insight through familiar surfaces:

- **Google Docs**: the written weekly pulse
- **Gmail**: a draft email sent to yourself (or an alias)

All Google integration goes through **MCP servers**, so the project never handles credentials or writes REST plumbing directly.

---

## 2. End-to-End Flow (Definition of Done)

1. **Ingest**: Pull recent App Store and Play Store reviews for Groww, within the constraints in section 6. **Version 1 uses Play Store reviews only**, and App Store reviews are added in version 2 (see section 9).
2. **Classify**: Group the reviews into a fixed set of product themes (at most 7).
3. **Summarize**: Distill a one-page weekly note.
4. **Publish**: Put the note in a **Google Doc** where stakeholders can read it.
5. **Notify**: Create a **Gmail draft** to yourself or an alias that contains the pulse or links to it.

```
Public review exports ──► Normalize ──► Theme classifier (≤7) ──► One-page note (≤250 words)
                                                                        │
                                                    ┌───────────────────┴───────────────────┐
                                                    ▼                                       ▼
                                         Google Docs (via MCP)                    Gmail draft (via MCP)
```

---

## 3. Deliverables

### Weekly One-Page Pulse

The pulse must include:

| Section | Requirement |
|---|---|
| **Top themes** | The **top 3** themes (a subset of the ≤7 themes): what people talk about most |
| **User quotes** | **3** real, **verbatim** snippets from reviews, with no invented wording and anonymized |
| **Action ideas** | **3** concrete next steps grounded in the themes |

### Email Draft

- A **Gmail draft** addressed to yourself or an alias.
- It contains the weekly note **or** a clear pointer (link) to the Google Doc.

---

## 4. Who This Helps

| Audience | Why |
|---|---|
| **Product / Growth** | Prioritize fixes and improvements from real signals |
| **Support** | Align messaging with what users are actually saying |
| **Leadership** | A one-page health check without drowning in raw reviews |

---

## 5. What Must Be Built

1. **Review import**
   - Cover roughly the **last 8–12 weeks** of reviews.
   - Fields: whatever the export provides, e.g. **rating, title, text, date**.
   - Sources: App Store and Play Store (public exports only). Version 1 uses the Play Store only.

2. **Theme classification**
   - Group reviews into **at most 7 themes**, using local keyword rules and embeddings with no LLM.
   - The Groww themes are:
     1. App performance & reliability
     2. Trading, orders & charts
     3. Charges & brokerage
     4. Customer support
     5. Money movement & account access
     6. Mutual funds & SIP
     7. Feature requests & usability
   - Reviews that name no product area go to `other`, which is not counted as a theme.

3. **Weekly note generation**
   - Top 3 themes
   - 3 user quotes (verbatim, anonymized)
   - 3 action ideas
   - Scannable, **≤250 words**

4. **Email draft**
   - A draft containing the note (or a link to it), addressed to yourself or an alias.

---

## 6. Key Constraints

| Area | Constraint |
|---|---|
| **Review sourcing** | Use **public review exports only**. No scraping behind store logins and no ToS-violating automation. |
| **Themes** | **Maximum 7** themes for classification. The written pulse highlights the **top 3**. |
| **Length** | Keep the note scannable and **≤250 words** where applicable. |
| **Privacy** | **No PII** in any artifact: no usernames, emails, device IDs, or other identifiable reviewer data. Quotes must be anonymous, with identifying details stripped as needed. |
| **Quote fidelity** | Quotes must be **verbatim** from reviews, never paraphrased or invented. |

---

## 7. Integrations: Google Docs & Gmail via MCP

- Use **MCP (Model Context Protocol) servers** for Google Docs and Gmail, for example to:
  - Create or update the pulse document (Docs)
  - Create the draft message (Gmail)
- **Do not** integrate Google APIs directly. A bespoke OAuth client plus REST client code must not be the primary integration path.
- MCP servers expose tools the agent or app can call. Leaning on that pattern keeps Docs and Gmail consistent with the course tooling and avoids duplicating auth and HTTP plumbing.
- Use whichever MCP servers or connectors the environment provides for Docs and Gmail. The requirement is **MCP-first**, not "call Google APIs manually".

---

## 8. Acceptance Checklist

- [ ] Reviews from roughly the last 8–12 weeks imported from public exports (version 1: Play Store; version 2: adds App Store)
- [ ] Reviews grouped into ≤7 themes
- [ ] One-page note with the top 3 themes, 3 verbatim quotes, and 3 action ideas
- [ ] Note is ≤250 words and scannable
- [ ] No PII anywhere (quotes anonymized; no usernames, emails, or device IDs)
- [ ] Note published to a Google Doc **via MCP**
- [ ] Gmail draft to self or an alias, containing or linking to the note, created **via MCP**
- [ ] No direct Google API / custom OAuth integration as the primary path

---

## 9. Open Items

- **Review export method**: Choose a compliant, public export source for the Play Store.
- **Scope decision (resolved)**: Version 1 runs on **Play Store reviews only**. Apple's public customer-reviews RSS feed returned no entries when checked on 27 Dec 2026, so App Store ingestion is deferred to version 2. It will use the RSS feed if it recovers, or a manual public export.
- **Theme limit (resolved)**: The limit was raised from 5 to **7 themes** so that every product area, including Feature requests & usability, keeps its own reviews and quotes stay on topic.
- **MCP servers (resolved)**: Delivery uses [email-docs-mcp](https://github.com/yadavatul5/email-docs-mcp). It only appends to an existing Doc and sends email, so each week is appended to one running Doc and the email is sent directly instead of being drafted.
- **Recipient (resolved)**: Your own Gmail address, set in `delivery.email_to`.
- **Scheduling (resolved)**: GitHub Actions runs the pipeline every **Monday at 09:00 IST** for the week that just ended.
