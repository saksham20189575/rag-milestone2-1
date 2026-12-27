# Mutual Fund FAQ Assistant (Facts-Only Q&A)

> Detailed context for [`problemStatement.txt`](./problemStatement.txt). Sections 1–11 restate the source requirements. Section 12 records gaps and conflicts found in them, with suggested handling that has not been agreed yet.

## 1. Overview

Build a **facts-only FAQ assistant** for mutual fund schemes, using **Groww** as the reference product context. The assistant answers objective, verifiable questions by retrieving information exclusively from official public sources, such as AMC (Asset Management Company), AMFI and SEBI websites.

It must not give investment advice, opinions or recommendations. Every response includes a single, clear source link and meets the constraints on clarity, accuracy and compliance.

**Guiding principle:** accuracy over intelligence.

## 2. Objective

Design and implement a lightweight **Retrieval-Augmented Generation (RAG)** assistant that:

- answers factual queries about mutual fund schemes,
- uses a curated corpus of official documents, and
- gives concise, source-backed responses.

## 3. Target Users

| User | Need |
| --- | --- |
| Retail investors | Look up facts while comparing mutual fund schemes |
| Customer support and content teams | Handle repetitive mutual fund queries |

## 4. Corpus Definition

Select **one AMC**. The listed schemes are all from **HDFC Mutual Fund**.

| Scheme (from URL) | Category (inferred from name) | URL |
| --- | --- | --- |
| HDFC Mid Cap Fund (Direct, Growth) | Mid cap | https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth |
| HDFC Small Cap Fund (Direct, Growth) | Small cap | https://groww.in/mutual-funds/hdfc-small-cap-fund-direct-growth |
| HDFC Large Cap Fund (Direct, Growth) | Large cap | https://groww.in/mutual-funds/hdfc-large-cap-fund-direct-growth |
| HDFC Silver ETF FoF (Direct, Growth) | Commodity (silver) fund of funds | https://groww.in/mutual-funds/hdfc-silver-etf-fof-direct-growth |
| HDFC Multi Cap Fund (Direct, Growth) | Multi cap | https://groww.in/mutual-funds/hdfc-multi-cap-fund-direct-growth |

## 5. Functional Requirements

### 5.1 Supported query types

The assistant answers facts-only queries such as:

- Expense ratio of a scheme
- Exit load details
- Minimum SIP amount
- ELSS lock-in period
- Riskometer classification
- Benchmark index
- How to download statements or capital gains reports

### 5.2 Response format

Every response must:

1. be at most **3 sentences**,
2. include **exactly one** citation link, and
3. include the footer `Last updated from sources: <date>`.

Illustrative template:

```text
<Factual answer in 1–3 sentences.>
Source: <one official link>
Last updated from sources: <date>
```

## 6. Refusal Handling

The assistant must refuse non-factual or advisory queries, for example:

- "Should I invest in this fund?"
- "Which fund is better?"

A refusal must:

- be polite and clearly worded,
- reinforce the facts-only limitation, and
- provide a relevant educational link (for example, an AMFI or SEBI resource).

## 7. User Interface (Minimal)

The interface includes:

- a welcome message,
- three example questions, and
- a visible disclaimer: **"Facts-only. No investment advice."**

## 8. Constraints

### 8.1 Data and sources

- Use only official public sources (AMC, AMFI, SEBI).
- Do not use third-party blogs or aggregator websites.

### 8.2 Privacy and security

Do not collect, store or process:

- PAN or Aadhaar numbers
- Account numbers
- OTPs
- Email addresses or phone numbers

### 8.3 Content restrictions

- No investment advice or recommendations.
- No performance comparisons or return calculations.
- For performance-related queries, provide a link to the official factsheet only.

### 8.4 Transparency

- Responses are short, factual and verifiable.
- Every answer includes a source link and a last updated date.

## 9. Expected Deliverables

- **README** containing:
  - setup instructions,
  - selected AMC and schemes,
  - architecture overview (RAG approach), and
  - known limitations.
- **Disclaimer snippet:** "Facts-only. No investment advice."

## 10. Success Criteria

- Accurate retrieval of factual mutual fund information
- Strict adherence to facts-only responses
- Consistent inclusion of valid source citations
- Proper refusal of advisory queries
- Clean, minimal and user-friendly interface

## 11. Summary

The goal is a trustworthy, transparent and compliant mutual fund FAQ assistant. Users should receive only verified, source-backed financial information, without advisory bias or speculative content.

## 12. Open Questions and Suggested Handling

These points come from reading the source document. The suggestions are proposals, not requirements.

| # | Gap or conflict | Suggested handling |
| --- | --- | --- |
| 1 | The corpus URLs are on **Groww**, but section 8.1 allows only AMC, AMFI and SEBI sources and bans aggregators. | Confirm with the requirement owner. One option is to use the Groww pages only to pick the schemes, then ingest and cite HDFC AMC, AMFI and SEBI documents. |
| 2 | **ELSS lock-in** is an example query, and ELSS and flexi-cap are named as example categories, but no listed scheme is either. | Add an HDFC ELSS scheme, or answer ELSS lock-in as a general fact from an AMFI or SEBI source. |
| 3 | Statement and capital gains download steps are unlikely to be covered by scheme pages. | Add official AMC or registrar help pages to the corpus, and confirm that a registrar counts as an official source. |
| 4 | It is unclear whether the source link and footer count toward the 3-sentence limit. | Count only the answer text. |
| 5 | It is unclear whether refusals need the footer. | Include the educational link as the single citation, and add the footer for consistency. |
| 6 | "Last updated from sources" does not say which date to use. | Use the date the cited document was last fetched. |
| 7 | No rule covers questions that are out of corpus or have no reliable answer. | Say the information is unavailable and link to the relevant official site, without guessing. |
| 8 | No tech stack, refresh frequency or evaluation method is specified. | Decide these during design, and record them in the README. |
