# Nova Keys Reseller API

Connect a reseller bot to Nova Keys in three steps: enable access in the admin panel, create a reseller key from **Reseller / API** in the shop bot, then call the endpoints below. Keep the key on your server. Never put it in a browser, mobile app, public repository, or customer-facing message.

Base URL: `https://tg-shop-production-7680.up.railway.app/api/v1`

## Authentication

Send `X-API-Key: YOUR_RESELLER_KEY` on every request. A disabled API returns `503`; an invalid key returns `401`. Keys are private to the Telegram account that created them. The available balance is that account's shop wallet.

## List products and stock

`GET /reseller/products`

Response contains the wallet `balance`, and each active product explicitly enabled for reseller access in the admin product editor: `id`, `name`, wholesale `price`, `currency`, current `stock`, and `delivery_mode`. Products not enabled for the reseller API are omitted. Set the customer-facing retail price in your own bot; the Nova Keys purchase is charged at the listed store price.

## Purchase

`POST /reseller/purchases` with JSON:

```json
{"product_id":"PRODUCT_UUID","quantity":1,"request_id":"order-2026-000001"}
```

Use a unique, stable `request_id` (8–14 letters, numbers, underscores, or hyphens) and reuse it for retries. Success returns an order code, status, amount charged, and automatic delivery where applicable. Purchases fail with `409` if the product is inactive, stock is insufficient, the reseller wallet cannot cover the full price, or the final price is zero. Every successful reseller purchase therefore debits a positive amount from the reseller's wallet. Manual-delivery products return a pending order status; contact support to arrange fulfillment.

## Examples

```bash
curl -H 'X-API-Key: YOUR_RESELLER_KEY' \
  https://tg-shop-production-7680.up.railway.app/api/v1/reseller/products

curl -X POST -H 'Content-Type: application/json' \
  -H 'X-API-Key: YOUR_RESELLER_KEY' \
  -d '{"product_id":"PRODUCT_UUID","quantity":1,"request_id":"order-2026-000001"}' \
  https://tg-shop-production-7680.up.railway.app/api/v1/reseller/purchases
```

## Errors

`401` invalid/missing key · `409` purchase rejected · `503` reseller API disabled. Always check the HTTP status and do not fulfill a customer order unless the API returned a successful purchase. Poll product stock before offering items and handle a stock race by telling the customer the item is unavailable.
