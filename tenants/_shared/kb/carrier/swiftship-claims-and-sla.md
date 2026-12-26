---
tenant: _shared
corpus: carrier
doc_id: carrier/swiftship-claims-and-sla
title: SwiftShip Ground — Claims and Service Levels
version: 1
effective_from: 2026-01-01
---

# SwiftShip Ground — Claims and Service Levels

## Service Overview

SwiftShip Ground is ShipRight's default economy carrier for parcels up to 30 kg. Standard transit time is 3 to 7 business days within the continental United States. Every parcel receives a tracking number at label creation and is scanned at pickup, at each sorting hub, when loaded for delivery, and at delivery.

## Tracking Statuses

| Status | Meaning |
|---|---|
| `label_created` | Label printed; parcel not yet picked up |
| `in_transit` | Scanned at pickup or a sorting hub |
| `out_for_delivery` | Loaded on the local delivery vehicle |
| `delivered` | Delivery scan recorded at the destination |
| `exception` | Delay or problem (weather, address issue, damage at hub) |
| `lost` | Declared lost by SwiftShip |

An `exception` status does not mean the parcel is lost. Most exceptions resolve within 2 business days.

## Lost Packages

A SwiftShip parcel is treated as lost when **no tracking scan has been recorded for 5 consecutive days** while the parcel is in transit, or when SwiftShip explicitly sets the status to `lost`. Before 5 days without a scan, the parcel is considered delayed, not lost, and no replacement or claim should be started.

## Delivered But Not Received

When tracking shows `delivered` but the recipient reports the parcel is missing, SwiftShip requires a **48-hour investigation window** starting at the delivery scan. During this window customers should check with neighbors, building mailrooms, and safe-drop locations. Parcels are frequently found within this window. After 48 hours, the shipper may file a missing-parcel claim.

## Damage Claims

Damage claims must be filed **within 60 days** of the delivery date. SwiftShip requires:

- Photos of the outer box showing the damage.
- Photos of the damaged item.
- The original packaging retained until the claim is closed.

Claims without photos are rejected by SwiftShip.

## Liability

SwiftShip's liability is capped at **$100.00 per parcel** unless additional declared value was purchased at label creation. Losses above the cap are absorbed by the merchant or by ShipRight according to the merchant agreement.

## Claim Processing Time

SwiftShip resolves claims within 10 business days of receiving complete documentation. Merchants should not wait for claim resolution before helping the customer; replacement or refund decisions follow the merchant's own policy.
