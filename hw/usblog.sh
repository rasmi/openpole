#!/bin/sh
# Record macOS's kernel USB messages while a hardware step runs. Host side only:
# sends nothing to any device. macOS does not keep these lines in its log store,
# so without this a failed enumeration leaves no record.
mkdir -p "$(dirname "$0")/recordings"
exec /usr/bin/log stream --style compact --info --debug \
  --predicate 'sender == "IOUSBHostFamily" OR senderImagePath CONTAINS "AppleUSBXHCI"' \
  > "$(dirname "$0")/recordings/usb-$(date +%Y%m%d-%H%M%S).log"
