# Funding SmoothCast

SmoothCast is free software under GPL-3.0-or-later. Donations are optional and
buy no features, priority or paywall. Donations are not charitable gifts and are
not tax deductible; do not describe them that way.

## How the app uses it

The desktop About dialog shows a "Support SmoothCast" link only when a
Stripe-hosted Payment Link is configured (`src/donate.py`). The link opens in
the browser on an explicit click. The app does no network work for it, sends no
identifiers or room tokens, and never handles card data.

- Set the link in `DONATE_URL` in `src/donate.py`, or for a single run with the
  `SMOOTHCAST_DONATE_URL` environment variable.
- Only `https://buy.stripe.com/...` and `https://donate.stripe.com/...` are
  accepted; anything else hides the entry.
- Web and installer entry points (#759) wait for an owner-approved funding page.

## Owner checklist (Stripe)

1. Create or open the Stripe account and complete identity and payout-bank
   verification (owner only).
2. Choose and approve the public account name shown on receipts.
3. Work in test mode first; create every link in test mode, then recreate it in
   live mode. Test and live links are different objects.
4. Create the Payment Links in the matrix below.
5. Turn on customer receipts and set the support email shown on them.
6. Paste only the live `buy.stripe.com` URL into `DONATE_URL`, reviewed as a
   normal develop change. `main` integration stays owner-controlled.

## Payment Link matrix

| Link | Mode | Amount | Notes |
| --- | --- | --- | --- |
| One-off | payment | customer chooses | Default link used by the app |
| Monthly | subscription | fixed tiers | Cancel any time from the Stripe receipt |

## Receipts, refunds, cancellation

- Stripe emails a receipt for every successful payment.
- Refunds are issued by the owner in the Stripe Dashboard; state the policy on
  the funding page before going live.
- Subscribers cancel through the link in their receipt or the Stripe customer
  portal.

## Records

Keep Stripe payout and fee reports with your normal bookkeeping. Tax treatment
depends on your circumstances; ask an accountant. This file is not tax advice.

## Never commit

API keys (`sk_`, `rk_`, `whsec_`), account identifiers or payment details. Use
`stripe login` or `STRIPE_API_KEY` in your shell.
