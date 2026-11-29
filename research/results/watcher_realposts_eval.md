# Telegram watcher on real posts: leave-one-channel-out evaluation

Generated 2026-11-29T10:56:48 UTC. 4785 labelled public posts from 21 watched channels; every channel is scored by a model trained without it.
Labels: unrelated 2302, payout_mule 1094, usdt_p2p 678, crypto_investment_scam 555, task_job_scam 136, account_sale 15, legit_finance 5

A post is 'fraud' when its label is one of the fraud categories. 'Case' = routed MEDIUM or HIGH. A channel is flagged when at least 3 of its posts became cases; channels are compared with the reviewers' verdict.

Classifier on distinct texts counts each different text once per channel (a rate card reposted 500 times counts once): this is the honest figure. 'All posts' counts every repost.

| Variant | Classifier, distinct texts P / R / F1 | Classifier, all posts P / R / F1 | Cases P / R / F1 | Case false-positive rate | HIGH (fraud / all) | HIGH in the last 7 days | Channels P / R |
|---|---|---|---|---|---|---|---|
| new model: real posts + all template posts, channel score off | 0.96 / 0.79 / 0.87 | 0.99 / 0.94 / 0.97 | 0.99 / 0.92 / 0.96 | 0.01 | 8 / 8 | 0 of 103 posts | 1.00 / 0.86 (12 of 14 fraud channels, 0 legit flagged) |
| new model: real posts + all template posts, channel score on (weight 10) | 0.96 / 0.79 / 0.87 | 0.99 / 0.94 / 0.97 | 0.99 / 0.93 / 0.96 | 0.01 | 390 / 390 | 0 of 103 posts | 1.00 / 0.86 (12 of 14 fraud channels, 0 legit flagged) |
| previous model, channel score off | 0.35 / 0.61 / 0.44 | 0.62 / 0.49 / 0.55 | 0.64 / 0.48 / 0.55 | 0.29 | 1 / 31 | 0 of 103 posts | 0.71 / 0.71 (10 of 14 fraud channels, 4 legit flagged) |
