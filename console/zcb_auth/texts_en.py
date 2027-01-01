
from __future__ import annotations


BAD_REQUEST = "Invalid request"
BAD_ORIGIN = "The request came from the wrong place"
TOO_LARGE = "Request too large"
NOT_FOUND = "No such address"
NO_METHOD = "Method not supported"
INTERNAL = "Internal server error"
LOGIN = "This device isn't set up yet, or you have to add it again"
REVERIFY = "Enter the 6-digit code from your authenticator"
DENIED = ("This device wasn't added. Either the link or the code is wrong, the link has been used or has expired, or "
          "there were too many tries. Make a new link and try again.")
BAD_CODE = "Wrong code. After 5 wrong codes in a row, this device is signed out."
LOCKED = "Too many wrong codes. Try again in 15 minutes."
TOO_MANY = "Too many tries. Try again in ten minutes."
NO_DEVICE = "There's no such device"
DEVICE_UNNAMED = "Unnamed device"
PAGE_NEEDS_JS = "This page needs JavaScript."
PAGE_CLOSED = "This device isn't set up yet. Make a one-time link on a device that is, and open it here."


CLI_NO_DB = "There's no database file {path}. If this is the first time, run add-user."
CLI_BAD_NAME = "Use only letters, digits and _ - . in a name, 32 characters at most"
CLI_NAME_TAKEN = "There's already a {name}. To change the authenticator key, use reset-totp."
CLI_NO_USER = "There's nobody called {name}"
CLI_USER_LOCKED = "{name} is locked. Run unlock first."
CLI_NO_ORIGIN = "The site's address isn't known yet: the service hasn't started with this database. Add --origin https://…"
CLI_BAD_ORIGIN = "That isn't a site's address. Write it as https://domain"
CLI_NO_DEVICE = "There's no device number {id}"
CLI_ADDED = "Added {name} ({role})."
CLI_RESET = "{name} has a new authenticator key. Devices signed out: {count}. Unused links no longer work."
CLI_SECRET_INTRO = "Scan the QR code below with an authenticator app, or type in the key. It's shown only this once:"
CLI_SECRET = "Key: {secret}"
CLI_URI = "Address: {uri}"
CLI_NO_QR = "(There's no QR code, because qrencode isn't installed. Type the address or the key above into the authenticator.)"
CLI_LINK = "A one-time link for {name}. It works once, for {minutes} minutes, and you still need a code after opening it:"
CLI_REVOKED = "Device {id} is signed out."
CLI_LOGGED_OUT = "Devices signed out: {count}. Unused links no longer work."
CLI_LOCKED = "{name} is locked. Devices signed out: {count}."
CLI_UNLOCKED = "{name} is unlocked."
CLI_NOBODY = "Nobody yet."
CLI_NO_DEVICES = "No devices are set up."
CLI_NO_AUDIT = "Nothing recorded yet."
CLI_STATE_OK = "ok"
CLI_STATE_LOCKED = "locked"
CLI_STATE_WAIT = "codes paused until {time}"
CLI_EXPIRED = " (expired)"
CLI_USERS_HEAD = "id  name  role  state  devices  added"
CLI_DEVICES_HEAD = "device  person  name  added  last used  expires  browser"
CLI_AUDIT_HEAD = "time  person  device  from  action  detail"
CLI_ACTION = " ({action})"

ACTIONS = {
    "add-user": "person added",
    "reset-totp": "authenticator key changed",
    "lock": "locked",
    "unlock": "unlocked",
    "locked": "wrong codes, paused",
    "link": "link made",
    "enroll": "device set up",
    "enroll-refused": "device not set up, refused",
    "verify": "code accepted",
    "code-wrong": "wrong code",
    "device-out": "wrong codes, device signed out",
    "revoke": "device removed",
    "logout": "device signed out",
    "logout-all": "all devices signed out",
    "expired": "device has to be added again",
}
