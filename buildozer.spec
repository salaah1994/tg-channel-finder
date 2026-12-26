[app]
title = TG Channel Finder
package.name = tgchannelfinder
package.domain = org.salah.tgfinder

source.dir = .
source.include_exts = py,png,jpg,kv,atlas,ttf

version = 0.1

# المكتبات المطلوبة — كلها بايثون خالص (سهلة البناء على buildozer)
requirements = python3,kivy,telethon,pyaes,rsa,pyasn1,qrcode

orientation = portrait
fullscreen = 0

# الإنترنت فقط
android.permissions = INTERNET

android.api = 34
android.minapi = 24
android.ndk_api = 24

# معمارية واحدة لتسريع البناء (تكفي معظم الهواتف الحديثة).
# أضف armeabi-v7a لو كان هاتفك قديماً: arm64-v8a,armeabi-v7a
android.archs = arm64-v8a

# يسمح بالاتصالات (تلكرام يستخدم منافذه الخاصة)
android.allow_backup = 1

# قبول تراخيص SDK تلقائياً وعدم محاولة تحديثه (نستخدم SDK المثبّت مسبقاً على الخادم)
android.accept_sdk_license = True
android.skip_update = True
# إصدار NDK مستقر ومعروف يعمل مع python-for-android
android.ndk = 25b

log_level = 2

[buildozer]
warn_on_root = 0
