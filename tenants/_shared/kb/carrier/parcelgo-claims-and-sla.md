---
tenant: _shared
corpus: carrier
doc_id: carrier/parcelgo-claims-and-sla
title: ParcelGo Express — Claims and Service Levels
version: 1
effective_from: 2026-01-01
---

# ParcelGo Express — Claims and Service Levels

## Service Overview

ParcelGo Express is ShipRight's premium carrier, used for high-value and fragile shipments. Standard transit time is 1 to 3 business days. ParcelGo scans parcels at pickup, at every hub transfer, at departure for delivery, and at delivery, with signature capture available on request.

## Tracking Statuses

| Status | Meaning |
|---|---|
| `label_created` | Label printed; parcel not yet picked up |
| `in_transit` | Scanned at pickup or a hub |
| `out_for_delivery` | On the delivery route |
| `delivered` | Delivery scan recorded |
| `exception` | Delay or problem requiring attention |
| `lost` | Declared lost by ParcelGo |

## Lost Packages

Because ParcelGo is an express service, a parcel is treated as lost when **no tracking scan has been recorded for 3 consecutive days** while in transit, or when ParcelGo sets the status to `lost`. Before 3 days without a scan, the parcel is considered delayed.

## Delivered But Not Received

When tracking shows `delivered` but the recipient reports it missing, ParcelGo requires a **48-hour investigation window** from the delivery scan. ParcelGo contacts the driver and reviews GPS delivery coordinates during this time. After 48 hours, a missing-parcel claim may be filed.

## Damage Claims

Damage claims must be filed **within 30 days** of the delivery date. ParcelGo requires:

- Photos of the outer packaging and any visible damage.
- Photos of the damaged item.
- A short description of how the damage was discovered.

## Liability

ParcelGo's liability is capped at **$250.00 per parcel** unless additional declared value was purchased. Fragile items such as glass and ceramics are covered only if packed to ParcelGo's fragile-packaging standard.

## Claim Processing Time

ParcelGo resolves complete claims within 5 business days. Merchants may replace or refund items before the claim is resolved, following their own policy.
