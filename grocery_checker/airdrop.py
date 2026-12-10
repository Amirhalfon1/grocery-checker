"""Send a file with AirDrop from this Mac (opens the system AirDrop picker). macOS only, stdlib only:
the AppKit sharing service is reached through osascript's JavaScript (JXA) bridge."""
from __future__ import annotations

import subprocess
import sys
from datetime import datetime
from pathlib import Path

_JXA = r"""
ObjC.import('AppKit');
var FILE = '';
ObjC.registerSubclass({
  name: 'GCAppDelegate',
  protocols: ['NSApplicationDelegate', 'NSSharingServiceDelegate'],
  methods: {
    'applicationDidFinishLaunching:': { types: ['void', ['id']], implementation: function () {
      const svc = $.NSSharingService.sharingServiceNamed($.NSSharingServiceNameSendViaAirDrop);
      svc.delegate = this;
      $.NSApp.activateIgnoringOtherApps(true);
      svc.performWithItems($.NSArray.arrayWithObject($.NSURL.fileURLWithPath(FILE)));
    } },
    'sharingService:didShareItems:': { types: ['void', ['id', 'id']], implementation: function () { $.NSApp.terminate(null); } },
    'sharingService:didFailToShareItems:error:': { types: ['void', ['id', 'id', 'id']], implementation: function (s, i, e) { console.log('fail ' + e.localizedDescription.js); $.NSApp.terminate(null); } },
  },
});
function run(argv) {
  FILE = argv[0];
  const app = $.NSApplication.sharedApplication;
  app.setActivationPolicy($.NSApplicationActivationPolicyRegular);
  app.delegate = $.GCAppDelegate.alloc.init;
  app.performSelectorWithObjectAfterDelay('terminate:', $(), 300);
  app.run;
}
"""


def available() -> bool:
    return sys.platform == "darwin"


def send_html(html: str, folder: Path, keep: int = 10) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"סל-קניות-{datetime.now():%Y-%m-%d-%H%M}.html"
    path.write_text(html, encoding="utf-8")
    for old in sorted(folder.glob("*.html"), key=lambda p: p.stat().st_mtime)[:-keep]:
        old.unlink(missing_ok=True)
    # the picker stays open (up to 5 minutes) after we return; the process exits by itself
    subprocess.Popen(["osascript", "-l", "JavaScript", "-e", _JXA, str(path)],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    return path
