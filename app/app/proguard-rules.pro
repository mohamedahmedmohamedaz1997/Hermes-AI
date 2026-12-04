# v1.3.3 — R8 keep rules for the release build (minifyEnabled = true).
# The WebView calls the JS bridges BY NAME from JavaScript, and Android
# instantiates the BroadcastReceiver by name from the manifest — R8 must
# never strip, rename or obfuscate any of them.

# JS bridges: every @JavascriptInterface method on MainActivity's
# anonymous bridge classes (MuseClawScroll / MuseClawClipboard /
# MuseClawRecorder). Keep the methods and their names.
-keepclassmembers class com.museclaw.app.MainActivity$* {
    @android.webkit.JavascriptInterface <methods>;
}
-keep class com.museclaw.app.MainActivity { *; }

# Background reply-check receiver (instantiated by the system).
-keep class com.museclaw.app.MessageCheckReceiver { *; }

# BuildConfig fields are read by the app and the receiver.
-keep class com.museclaw.app.BuildConfig { *; }
