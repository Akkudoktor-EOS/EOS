# Vendor device pictures are linked and cached locally

Backported-from: b0661/AEOZ ADR 0018

The device pages of the documentation and EOSdash show a picture of each device a device
controller drives. The product photos of the vendors (e.g. SMA, BYD) are copyrighted, and their
press terms allow editorial use, not redistribution under the Apache-2.0 license of EOS. EOS
therefore never stores a vendor picture in the repository or in the documentation build: the
device description of a controller type names the vendor's image URL and product page, the
documentation displays the picture from that URL, and the EOS server fetches it once and caches
it locally at runtime (`CacheFileStore`, keyed by the image URL) for EOSdash to show.

## Considered Options

- **Pictures in the repository**: rejected. Redistribution needs the vendor's written permission
  for every picture.
- **Own line drawings**: rejected. They show no real device, so a user cannot recognise the
  hardware they own.
- **EOSdash displays the vendor URL directly**: rejected. Every page view would contact the
  vendor from the user's browser, and the picture would be missing whenever EOS runs offline,
  which goes against local operation.
- **Product page link only**: rejected. The device is not visible where it is configured.

## Consequences

- A vendor that changes or removes its image URL breaks the picture in the documentation and for
  installations that have not cached it yet. The page and EOSdash then show the alt text and
  the product page link; the device description gets the new URL.
- The cache is a private copy on the user's machine; it is not shared, exported or served beyond
  the EOS server's own API.
- Replacing a vendor picture by one the project may redistribute (e.g. a contributor's own photo
  under Apache-2.0) is allowed and goes into the repository like any other asset.
