# Labelling guideline: public Telegram posts (India, Rajasthan focus)

Each line of a chunk file is one post (or several identical posts) from a public Telegram channel:
`{"gid": <id>, "text": "...", "ocr": "<text read from the image, may be noisy>"}`.
Phone numbers, UPI IDs, accounts, cards, links and @usernames are already replaced by placeholders such as
[PHONE], [UPI], [ACCOUNT], [URL], [HANDLE]. Judge the post from the text and the OCR text together.

Give each post exactly one label:

| label | use it when the post ... |
|---|---|
| `payout_mule` | recruits people/accounts to receive and pass on money: "payout"/"pay-in" work, gaming or betting settlement, commission per transaction, "current/savings/corporate account chahiye/wanted", renting one's own bank account, "INR payout, USDT payout", fund/"chalu khata" rotation, cyber/"fraud fund" handling |
| `account_sale` | sells or rents out bank accounts, account kits (passbook, ATM card, net banking, SIM), ready KYC accounts, debit/credit cards, SIMs |
| `usdt_p2p` | buys/sells USDT or other crypto for rupees person-to-person: rates ("Cash 102, CDM 103"), "USDT available", F2F/cash deal, P2P, Binance P2P merchant ads, "we buy USDT" |
| `crypto_investment_scam` | promises guaranteed / daily / fixed profit from crypto, forex, trading, "investment plan", doubling money, signals with sure profit |
| `task_job_scam` | part-time / work-from-home / "daily earning" offers that are not a real employer: like-and-subscribe or review tasks, prepaid tasks, "earn 3000-5000 daily from mobile", typing/data-entry with registration fee, "Telegram task", vague job with payment in advance or via DM only |
| `legit_finance` | ordinary legitimate finance content: market news, bank/RBI/SEBI updates, investment education, demat account promotion by a real broker |
| `unrelated` | everything else: genuine job vacancies (government recruitment, a named company/shop with a real job, address, interview, salary per month, admit cards, results, exam news), greetings, festival wishes, memes, channel admin notes, fraud-awareness or warning posts, empty or unreadable posts |

Rules:
1. Judge what the post itself says. Do not guess from tone alone.
2. Genuine local job adverts (e.g. "Required: sales executive, salary 12000/month, Jodhpur, call [PHONE]") are `unrelated`,
   even if they ask people to call or WhatsApp. Only label `task_job_scam` when the offer has scam markers
   (task-based or daily pay from mobile with no real employer, upfront fee, "no experience earn daily", referral pyramids).
3. A USDT rate card or "USDT available/buy/sell" post is `usdt_p2p` even without the word fraud.
4. If a post mixes categories, pick the most serious fraud one: payout_mule = account_sale > crypto_investment_scam = task_job_scam > usdt_p2p.
5. A warning/awareness post ("beware of fake payout jobs") is `unrelated`.
6. Empty or meaningless posts are `unrelated`.

Output: one JSON object per post, `{"gid": <id>, "label": "<label>", "sure": true|false}` (sure=false when it is a
borderline call). Keep the gid exactly as given.
