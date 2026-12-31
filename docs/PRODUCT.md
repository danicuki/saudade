# Product: a relationship secretary

## The problem

Over decades of email, many people have built a network of thousands of contacts: family,
friends, business partners, students, colleagues, people from projects that ended. Many left
the social networks that mediated those ties, or never relied on them, and lost a channel to
reach people. When someone creates something new (an article, a video, a book), they send it
to a handful of contacts, almost nobody replies, and the work never reaches the people who
would care about it.

Importing tens of thousands of email addresses into a newsletter platform like Substack looks
like a fix, but it fails:

- **Much of the list is dead.** Addresses from 15 or 20 years ago on providers that delete
  idle accounts, companies that shut down, people who changed addresses. Sending to them hurts
  sender reputation, and later messages land in everyone's spam folder.
- **Without consent, it is spam.** Platform terms require imported subscribers to have agreed
  to receive mail. Bulk messages from someone the recipient barely remembers trigger spam
  complaints, and complaints shut down the publication.
- **Even delivered mail goes unread.** A generic newsletter from someone you have not spoken to
  in 15 years gets an open rate near zero. A personal note that recalls what you did together
  and says why this piece fits them gets a reply.

What works is what a good secretary would do if they knew your whole history: pick who should
hear from you, on which channel, in what words, and at what pace — and let you approve and
send every message.

## What the system does

1. **Merges each person into one record**, whether they appear in email, WhatsApp, Signal,
   Telegram, LinkedIn, Facebook, Instagram, or Twitter, and shows why it merged them. When unsure, it
   asks you.
2. **Builds a profile for each person**: who they are (where they work, where they live, what
   language they write in, what they share), what their relationship with you is (closeness today
   and at peak — weighing two-way conversation in full, unanswered days for less, and capping
   long messages so a single huge message weighs no more than a medium one — roles with
   weight and time period, a written story of the relationship, peak years, shared groups and
   mutual contacts, conversation topics), and how to reach them today (which channel still
   works).
3. **Brings what you create to the people who care**: paste a link or text, and the system
   finds who has talked with you about that topic, groups them into bands (close contacts,
   people worth reconnecting with, topic matches), writes a personal draft for each one, and
   lets you approve, edit, and send.
4. **Protects the pace**: tracks who received something recently, who asked not to be
   contacted, and who replied, so nobody gets tired out.
5. **Fills in public details**, only when you turn it on per provider (Gravatar, GitHub, a
   personal website the person lists in their signature), logging every outbound request first.

It comes in two forms. The **desktop app** (macOS and Windows) is for anyone: an installer, an
icon, a window of its own, and the data in the user's own account; closing the window closes
it ([INSTALL.md](INSTALL.md)). The **terminal** form (`contacts …`) is for a home server or a
developer, and is the only one that receives data from the relay.

## First-version screens

| Screen | Purpose |
|---|---|
| **Welcome** | First-run onboarding and data-intake assistant (`#/welcome`, `#/sources/add`): privacy guarantee, language choice, step-by-step export guides for each platform (including per-conversation WhatsApp `.txt`/`.zip` phone exports and one-click local WhatsApp copy in the macOS desktop app), drag-and-drop upload with content-based file recognition, entering multiple owner email addresses upfront, one-click map building with live progress, confirming or adding extra owner addresses, and an honest local-AI card that runs on this computer by default, offers explicit opt-in for another machine of yours on a private network (refusing `:cloud` models and public internet addresses), lists installed models, and downloads missing models by button without sending you to a terminal. |
| **Home** | Real counts of your network in layers that add up (talked with, one-way only, shared groups only, saved contacts only; companies and mailing lists kept separate), plus what needs your attention today: duplicates to review, active campaigns, people to reconnect with. On an empty database, invites you directly to bring in your data. |
| **What's new** | People who appeared since your last visit (or in the last 7, 30, or 90 days) — distinguishing a first-ever conversation from a newly imported contact — and conversations that moved, closest first, with long-silence badges ("after 3 years") and active group chats folded on their own line. |
| **People** | People only. Opens by default with known contacts — people who exchanged direct messages with you in either direction or whom you recorded information about — while keeping contacts without direct conversation stored in the database (reachable via a one-click toggle, text search, layer filters, or the **Preferences** setting to always show everyone). Search and filters (circle, gender, role, channel, working email, conversation text, in or not in one of your lists), sorted by closeness today or at peak, with page navigation and batch actions. |
| **Messages** | Browse and read your conversations across personal email and every imported messenger (WhatsApp, Signal, Telegram, ICQ, LinkedIn, Facebook, Instagram, Twitter/X), filtered by source (with per-source message facets), person (direct chats, shared groups, and email), text search with match navigation, date range, direction, and groups. |
| **Lists** | User-curated groups (`#/lists`), built from conversation/circle suggestions, manual picks, or a pasted/uploaded list of email addresses (such as existing newsletter subscribers, so **People** can show everyone not subscribed yet). Imported addresses that match nobody are listed on the list's page with the name that came with them and the people they may belong to; one click links an address to its person (who then joins the list), a search finds anyone the guess missed, and addresses of strangers can be set aside. |
| **Companies** | Companies, shops, banks, institutions, and services, kept apart with their own counts: message history, which of your people work there, "It's a person", and "Do not contact". |
| **Profile** | Everything known about one person, with the source of each fact; edit roles, write notes, add or remove manual email addresses, or mark "Do not contact". Where the person lives and their gender sit at the top, each with its own button to say it or correct it yourself; the side panel of **People** shows the same, so you can go down the list and fill them in. |
| **Map** | Closeness circles: who is close today and who was close once and cooled off, by role and topic (two-way conversations count in full, unanswered days weigh less, and long messages count no more than medium ones). |
| **Rewind** | Your life told in people, year by year: every year as a bar on one strip, today's date in earlier years with a line of what was said, the people who usually write around this date, and who marked each era. One year shows its numbers, its ten most present people and how each moved, who arrived, who came back after a long silence, who was missed, and the year day by day. A row of a past day opens the conversation at that moment. People only; whoever you keep out of contact counts in the numbers but is not named, unless you say so in **Preferences**. |
| **Review** | Side-by-side pairs that might be the same person for you to decide (or, for the most likely ones, a list to confirm in bulk); uncertain roles to confirm. |
| **Outreach** | One campaign per article, video, or book: who gets it, why, a draft for each message, and buttons to open in email or WhatsApp (pre-filled), copy, and mark as sent. |
| **Sources** | What was imported from each platform and covering which dates. |
| **Preferences** | Personal rules and **Demonstration** mode: open Saudade on invented **sample data** or on **my data disguised** (a separate invented database built strictly from the numerical shape `demo/shape.json` of your archive, verified by a byte-level privacy scan, with one-click return to your own data). |

## Strategy for a newsletter (and for each piece)

In waves, from closest to farthest, always as a personal message sent by you:

1. **Wave 1 — close (a few dozen people).** People present in your life today and people who
   were once very close. A short note on the channel you two actually use (WhatsApp, Signal,
   Telegram, email), with the piece and a light invitation to the newsletter.
2. **Wave 2 — topic matches (a few hundred).** People who have talked with you about the
   subject of the piece and have a working email address. Personal email sent from your own
   account in small daily batches (30 to 50) so it never looks like bulk mail.
3. **Wave 3 — people who replied.** Anyone who replies or says they want the newsletter joins
   the subscriber list with explicit consent. That consented list is the only one the system
   exports.

The metric is replies and conversations, not list size: how many replied, how many subscribed,
how many conversations started again.

## Beyond the first version

- **Owed replies:** people who wrote to you last and never got an answer.
- **Weekly reconnect:** three people a week to get back in touch with, chosen among contacts
  who cooled off, upcoming birthdays, and job changes, with the reason shown.
- **Who can introduce me:** to reach someone distant, the mutual contacts closest to you.
- **Detected replies:** on re-importing email and messengers, automatically mark who replied
  to a campaign.
- **Drafts straight into your mailbox:** with permission, place drafts directly into your
  email drafts folder (for example, in Gmail), ready to review and send.
- **Your timeline:** the topics of your life year by year (work, projects, interests), seen
  through what you wrote.
- **Families and couples:** map family circles, including other people's (who is married to
  whom, parents and children), from family groups, surnames, shared addresses, and what
  conversations say. Useful to avoid sending the same message twice to a couple and to see who
  introduces whom. *Started:* relations between people (spouse, family, colleagues, business,
  friends) are already inferred by rules, shown on each profile and under Review > Relations,
  and every answer teaches the rules; still to do: use them in campaigns (one message per
  couple) and on the circles map.
- **Ask your own archive:** a local assistant that searches your archive and answers citing
  the messages (pilot underway; see `docs/PERSONAL-MEMORY.md`).
- **Companies: history and communication.** Today companies are simply kept apart from people
  (Companies screen). Later: browse your history with each one (orders, contracts, support),
  message them, and perhaps run separate workflows. That is a different product and never mixes
  with people.
- **Your voice:** a local model trained on your own writing (blog posts, articles, sent text)
  to rewrite a finished draft in your style.

## Boundaries the system respects

- Nothing leaves your machine unless you explicitly turn it on.
- The system never sends a message on its own.
- "Do not contact" is permanent until you undo it.
- Former partners and people who never replied stay out of suggestions unless you add them
  yourself. For any other sensitive case, use "Do not contact".
