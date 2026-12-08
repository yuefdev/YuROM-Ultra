#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Verified S10 upgrade source contracts with per-model boot/FBE and APK identity continuity."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

ORDER = ('vbmeta', 'system', 'vendor', 'dtb', 'dtbo', 'boot')
SOURCE_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,47}$')
SHA256_RE = re.compile(r'^[0-9a-f]{64}$')

# Original v35-beta images (retained as IMAGES for full backwards compatibility).
IMAGES = {
    'SM-G970F': {
        'system': (5054021632, '3b9fa4d213a4a7c09afc2c5c3ff9a56a0565cc44b5e4d56112bf1d3b1bf6e5d1'),
        'vendor': (1153433600, '2b4c1e7eff6bd36ecbc76e811890692cc229e7d16040679fa591a199cbc7b2d1'),
        'boot': (57671680, 'ef5293c6d9edbca891d2f0887901eabd09e88a0e3c13e03325940fe36f3be7fb'),
        'dtb': (238908, '281b908f1049af0bfc4d795c52ba163c7710196380f9b147abb786ce06b58e9b'),
        'dtbo': (1239124, '1b1f8ad98093d0a53b2a64dfb636a9a71634e2bd1444ddf7d88bdea3761b3c83'),
        'vbmeta': (65536, 'bfa63d23078f7b1b80d69304f2d90040df0b6335f2372a9ba343bb3618657118'),
    },
    'SM-G973F': {
        'system': (5054373888, '691cfa2f74d20546385259e6020e38659e7766f56ccadda00d7780517b448654'),
        'vendor': (1153433600, '9846dfebc2031159ef4869fb6bafa970a5bf9784132ee02d10ee852239905202'),
        'boot': (57671680, '99bf2e7d589f9907e47861e1c8755264e32c39c108467b497f638aa93b4b7f10'),
        'dtb': (238908, '281b908f1049af0bfc4d795c52ba163c7710196380f9b147abb786ce06b58e9b'),
        'dtbo': (1624100, 'cf54186babb2635f40fdaa4a3c824ff6de7e53367e4316391c26b9534e10bf6a'),
        'vbmeta': (65536, '78ec4ec3b56653c4a2d9eea2bd9cd040c2c42c3247b38a0754a33d21bd601784'),
    },
    'SM-G975F': {
        'system': (5054369792, '19e404f0a6366d02e5470411664e86379d15c39542b0eec4f5f7e1bed1f0914a'),
        'vendor': (1153433600, 'c4abad808e92b717f0cd792ad78e5cd252e78686a5b070b38e57b62ce6fc3088'),
        'boot': (57671680, 'cbd3cf225457525176e53083e02ec216239e59e5f2542c3621ccff30b6cac088'),
        'dtb': (238908, '281b908f1049af0bfc4d795c52ba163c7710196380f9b147abb786ce06b58e9b'),
        'dtbo': (1807472, '1107472951e3ef5cc557dd5fc799dc3272e433df8ea23163866d9dbdf0abd31f'),
        'vbmeta': (65536, 'd7156b0b4d0d268517cbc73fe462e5992e0e567c1724d530dc56eb666bfa8651'),
    },
}

# Verified R37 r1 images (from R37 r1 per-model PACKAGE.json).
R37_R1_IMAGES = {
    'SM-G970F': {
        'system': (5467287552, '95a105f3e42290849294edb9ded95b2aea4eba2d3384aaefc24ab61b6a665c4c'),
        'vendor': (1153433600, 'fb653f9542af07aa2e2c59c013e893f4748222df5c4863cce931a8119ed35b4a'),
        'boot': (57671680, 'ef5293c6d9edbca891d2f0887901eabd09e88a0e3c13e03325940fe36f3be7fb'),
        'dtb': (238908, '281b908f1049af0bfc4d795c52ba163c7710196380f9b147abb786ce06b58e9b'),
        'dtbo': (1239124, '1b1f8ad98093d0a53b2a64dfb636a9a71634e2bd1444ddf7d88bdea3761b3c83'),
        'vbmeta': (65536, 'bfa63d23078f7b1b80d69304f2d90040df0b6335f2372a9ba343bb3618657118'),
    },
    'SM-G973F': {
        'system': (5468225536, 'a7a5c4704cb2c78c975ce9e8b754116e077a78a9182a698b413e1165f2c8c024'),
        'vendor': (1153433600, 'dac7e9202058431cef53170ae59be93bbc0ef03e00fd8ab92117f0bf8cc2347a'),
        'boot': (57671680, '2979c0efe7ad7c2c63c792e6a4e7ca1676387a78588f8bdf12a90c723d1b5fcc'),
        'dtb': (8388608, '27b840720c0042cfab32210c5fbc41a0abb299885476d91bfd6a649fe81ad960'),
        'dtbo': (8388608, '0d0f1e2f87e69c95b09c37e256ce7ec1fa3ee463200aae5d8676037b7fc9ea4d'),
        'vbmeta': (65536, '78ec4ec3b56653c4a2d9eea2bd9cd040c2c42c3247b38a0754a33d21bd601784'),
    },
    'SM-G975F': {
        'system': (5468229632, '6307b2affb2def5dcf3effd0f50e1b03a6b8438f579a854478949891cc43dcbd'),
        'vendor': (1153433600, 'b9fc7488f063d3c3b8cfce17665b02f856fe1e5e7645670d391732653b0fc1d2'),
        'boot': (57671680, 'cbd3cf225457525176e53083e02ec216239e59e5f2542c3621ccff30b6cac088'),
        'dtb': (238908, '281b908f1049af0bfc4d795c52ba163c7710196380f9b147abb786ce06b58e9b'),
        'dtbo': (1807472, '1107472951e3ef5cc557dd5fc799dc3272e433df8ea23163866d9dbdf0abd31f'),
        'vbmeta': (65536, 'd7156b0b4d0d268517cbc73fe462e5992e0e567c1724d530dc56eb666bfa8651'),
    },
}

# Verified R37 r3 images (from Drive R37 r3/*/PACKAGE.json).
R37_R3_IMAGES = {
    'SM-G970F': {
        'system': (5843357696, 'd7a28b69e5fe3760c2691e1d7bb29524985b6e448eb8a973f5839a362502539d'),
        'vendor': (1153433600, 'fb653f9542af07aa2e2c59c013e893f4748222df5c4863cce931a8119ed35b4a'),
        'boot': (57671680, 'ef5293c6d9edbca891d2f0887901eabd09e88a0e3c13e03325940fe36f3be7fb'),
        'dtb': (238908, '281b908f1049af0bfc4d795c52ba163c7710196380f9b147abb786ce06b58e9b'),
        'dtbo': (1239124, '1b1f8ad98093d0a53b2a64dfb636a9a71634e2bd1444ddf7d88bdea3761b3c83'),
        'vbmeta': (65536, 'bfa63d23078f7b1b80d69304f2d90040df0b6335f2372a9ba343bb3618657118'),
    },
    'SM-G973F': {
        'system': (5844250624, '2e9ff4058043a367e1347afae14a893df6648e915ee915b2a686208964eae0e7'),
        'vendor': (1153433600, 'dac7e9202058431cef53170ae59be93bbc0ef03e00fd8ab92117f0bf8cc2347a'),
        'boot': (57671680, '2979c0efe7ad7c2c63c792e6a4e7ca1676387a78588f8bdf12a90c723d1b5fcc'),
        'dtb': (8388608, '27b840720c0042cfab32210c5fbc41a0abb299885476d91bfd6a649fe81ad960'),
        'dtbo': (8388608, '0d0f1e2f87e69c95b09c37e256ce7ec1fa3ee463200aae5d8676037b7fc9ea4d'),
        'vbmeta': (65536, '78ec4ec3b56653c4a2d9eea2bd9cd040c2c42c3247b38a0754a33d21bd601784'),
    },
    'SM-G975F': {
        'system': (5844254720, 'ac2a69d1edd90738396884eb675f1c9186c7fef9043b22738421d9f151a75311'),
        'vendor': (1153433600, 'b9fc7488f063d3c3b8cfce17665b02f856fe1e5e7645670d391732653b0fc1d2'),
        'boot': (57671680, 'cbd3cf225457525176e53083e02ec216239e59e5f2542c3621ccff30b6cac088'),
        'dtb': (238908, '281b908f1049af0bfc4d795c52ba163c7710196380f9b147abb786ce06b58e9b'),
        'dtbo': (1807472, '1107472951e3ef5cc557dd5fc799dc3272e433df8ea23163866d9dbdf0abd31f'),
        'vbmeta': (65536, 'd7156b0b4d0d268517cbc73fe462e5992e0e567c1724d530dc56eb666bfa8651'),
    },
}

# Verified R37 r4 images (vendor/boot/dtb/dtbo/vbmeta unchanged from r1-r5; system from r4 incremental builds).
R37_R4_IMAGES = {
    'SM-G970F': {
        'system': (5821390848, '8a93a086db836f6cc6fd2e2fa39e5b4fd0af389822e3417bd20f67b5ba317944'),
        'vendor': (1153433600, 'fb653f9542af07aa2e2c59c013e893f4748222df5c4863cce931a8119ed35b4a'),
        'boot': (57671680, 'ef5293c6d9edbca891d2f0887901eabd09e88a0e3c13e03325940fe36f3be7fb'),
        'dtb': (238908, '281b908f1049af0bfc4d795c52ba163c7710196380f9b147abb786ce06b58e9b'),
        'dtbo': (1239124, '1b1f8ad98093d0a53b2a64dfb636a9a71634e2bd1444ddf7d88bdea3761b3c83'),
        'vbmeta': (65536, 'bfa63d23078f7b1b80d69304f2d90040df0b6335f2372a9ba343bb3618657118'),
    },
    'SM-G973F': {
        'system': (5822283776, 'f578e6a3a7fed854d784eb32779ef47a8427e24c15994dd43a650d4eab33207c'),
        'vendor': (1153433600, 'dac7e9202058431cef53170ae59be93bbc0ef03e00fd8ab92117f0bf8cc2347a'),
        'boot': (57671680, '2979c0efe7ad7c2c63c792e6a4e7ca1676387a78588f8bdf12a90c723d1b5fcc'),
        'dtb': (8388608, '27b840720c0042cfab32210c5fbc41a0abb299885476d91bfd6a649fe81ad960'),
        'dtbo': (8388608, '0d0f1e2f87e69c95b09c37e256ce7ec1fa3ee463200aae5d8676037b7fc9ea4d'),
        'vbmeta': (65536, '78ec4ec3b56653c4a2d9eea2bd9cd040c2c42c3247b38a0754a33d21bd601784'),
    },
    'SM-G975F': {
        'system': (5822287872, '3173c15a9f46a3e2ee6472218df68bff1318b1945c7573552b14a999ad4de38b'),
        'vendor': (1153433600, 'b9fc7488f063d3c3b8cfce17665b02f856fe1e5e7645670d391732653b0fc1d2'),
        'boot': (57671680, 'cbd3cf225457525176e53083e02ec216239e59e5f2542c3621ccff30b6cac088'),
        'dtb': (238908, '281b908f1049af0bfc4d795c52ba163c7710196380f9b147abb786ce06b58e9b'),
        'dtbo': (1807472, '1107472951e3ef5cc557dd5fc799dc3272e433df8ea23163866d9dbdf0abd31f'),
        'vbmeta': (65536, 'd7156b0b4d0d268517cbc73fe462e5992e0e567c1724d530dc56eb666bfa8651'),
    },
}

# Verified R37 r5 images (from Drive R37 r5/*/PACKAGE.json).
R37_R5_IMAGES = {
    'SM-G970F': {
        'system': (5821394944, '4a7c445ddf64c023bf615bc9c6580ceb00fbb8e857fd21541edc6dee771c66a9'),
        'vendor': (1153433600, 'fb653f9542af07aa2e2c59c013e893f4748222df5c4863cce931a8119ed35b4a'),
        'boot': (57671680, 'ef5293c6d9edbca891d2f0887901eabd09e88a0e3c13e03325940fe36f3be7fb'),
        'dtb': (238908, '281b908f1049af0bfc4d795c52ba163c7710196380f9b147abb786ce06b58e9b'),
        'dtbo': (1239124, '1b1f8ad98093d0a53b2a64dfb636a9a71634e2bd1444ddf7d88bdea3761b3c83'),
        'vbmeta': (65536, 'bfa63d23078f7b1b80d69304f2d90040df0b6335f2372a9ba343bb3618657118'),
    },
    'SM-G973F': {
        'system': (5822287872, '9f2995502c4bb19c6f745f2e5ad19824620bf73a21b25b3b1519e4a82f79b444'),
        'vendor': (1153433600, 'dac7e9202058431cef53170ae59be93bbc0ef03e00fd8ab92117f0bf8cc2347a'),
        'boot': (57671680, '2979c0efe7ad7c2c63c792e6a4e7ca1676387a78588f8bdf12a90c723d1b5fcc'),
        'dtb': (8388608, '27b840720c0042cfab32210c5fbc41a0abb299885476d91bfd6a649fe81ad960'),
        'dtbo': (8388608, '0d0f1e2f87e69c95b09c37e256ce7ec1fa3ee463200aae5d8676037b7fc9ea4d'),
        'vbmeta': (65536, '78ec4ec3b56653c4a2d9eea2bd9cd040c2c42c3247b38a0754a33d21bd601784'),
    },
    'SM-G975F': {
        'system': (5822291968, 'ca59ac8a69a1a7586eb58c8d3afaa9455b857726b5fcf8fdeab20165d6dfde93'),
        'vendor': (1153433600, 'b9fc7488f063d3c3b8cfce17665b02f856fe1e5e7645670d391732653b0fc1d2'),
        'boot': (57671680, 'cbd3cf225457525176e53083e02ec216239e59e5f2542c3621ccff30b6cac088'),
        'dtb': (238908, '281b908f1049af0bfc4d795c52ba163c7710196380f9b147abb786ce06b58e9b'),
        'dtbo': (1807472, '1107472951e3ef5cc557dd5fc799dc3272e433df8ea23163866d9dbdf0abd31f'),
        'vbmeta': (65536, 'd7156b0b4d0d268517cbc73fe462e5992e0e567c1724d530dc56eb666bfa8651'),
    },
}

# Verified R37 r6 images (from R37 r6 per-model PACKAGE.json).
R37_R6_IMAGES = {
    'SM-G970F': {
        'system': (5821431808, '332833ac76c10777a3cd7cc52318ddb4861246d903df64cda6b376edd319dfc1'),
        'vendor': (1153433600, '41d0afae45b114f499a8e78d37c59b26ad1a4aa7c37b6e907f3fd5735ba816fb'),
        'boot': (57671680, 'ef5293c6d9edbca891d2f0887901eabd09e88a0e3c13e03325940fe36f3be7fb'),
        'dtb': (238908, '281b908f1049af0bfc4d795c52ba163c7710196380f9b147abb786ce06b58e9b'),
        'dtbo': (1239124, '1b1f8ad98093d0a53b2a64dfb636a9a71634e2bd1444ddf7d88bdea3761b3c83'),
        'vbmeta': (65536, 'bfa63d23078f7b1b80d69304f2d90040df0b6335f2372a9ba343bb3618657118'),
    },
    'SM-G973F': {
        'system': (5822324736, 'c85d7189f469445cf2d07548de4cc7ef3c14b2d6367c0c401c4e16c3e9219c4b'),
        'vendor': (1153433600, 'c18b82279b3105a1f7e142f97f6338c757420cdda366e0477e90670055242525'),
        'boot': (57671680, '2979c0efe7ad7c2c63c792e6a4e7ca1676387a78588f8bdf12a90c723d1b5fcc'),
        'dtb': (8388608, '27b840720c0042cfab32210c5fbc41a0abb299885476d91bfd6a649fe81ad960'),
        'dtbo': (8388608, '0d0f1e2f87e69c95b09c37e256ce7ec1fa3ee463200aae5d8676037b7fc9ea4d'),
        'vbmeta': (65536, '78ec4ec3b56653c4a2d9eea2bd9cd040c2c42c3247b38a0754a33d21bd601784'),
    },
    'SM-G975F': {
        'system': (5822324736, '4754c6adaedf461fcca7b942ce4941366e3223e597a672c24ebe0a18dc10940f'),
        'vendor': (1153433600, '1e6e4ba4906379cf9e75dfd1bce61cd0dfa2af0c810479063a52fe31037b537d'),
        'boot': (57671680, 'cbd3cf225457525176e53083e02ec216239e59e5f2542c3621ccff30b6cac088'),
        'dtb': (238908, '281b908f1049af0bfc4d795c52ba163c7710196380f9b147abb786ce06b58e9b'),
        'dtbo': (1807472, '1107472951e3ef5cc557dd5fc799dc3272e433df8ea23163866d9dbdf0abd31f'),
        'vbmeta': (65536, 'd7156b0b4d0d268517cbc73fe462e5992e0e567c1724d530dc56eb666bfa8651'),
    },
}

# Verified R37 r7 images (from R37 r7 per-model PACKAGE.json).
R37_R7_IMAGES = {
    'SM-G970F': {
        'system': (5909843968, '2808967e235d746b7087a905ad1b20c0b2f9becb7f1911b2f300b174c32a8bfe'),
        'vendor': (1153433600, '6a3a6e09b4e9b33a1a30d2c5df410ee15e28e0a77d5c7cddcd5baa733914d83a'),
        'boot': (57671680, '217aaeaacbee25e4f756dfc22843b1f49961d67303f085b787754958be222ce4'),
        'dtb': (238908, '281b908f1049af0bfc4d795c52ba163c7710196380f9b147abb786ce06b58e9b'),
        'dtbo': (1239124, '1b1f8ad98093d0a53b2a64dfb636a9a71634e2bd1444ddf7d88bdea3761b3c83'),
        'vbmeta': (65536, 'bfa63d23078f7b1b80d69304f2d90040df0b6335f2372a9ba343bb3618657118'),
    },
    'SM-G973F': {
        'system': (5910769664, '46cd42b7c88b5c5993494dc471b1d2b4726a427a396f8a9605e569293bd94b9d'),
        'vendor': (1153433600, 'd92eb60f757b64a98857ac6f66e479ecacce1171e9daffa4b30e8cd3938ab4c9'),
        'boot': (57671680, '6391318e140ee78dba895fa64a366c5292a9cfc8c93ed34bab56f11b82961da3'),
        'dtb': (8388608, '27b840720c0042cfab32210c5fbc41a0abb299885476d91bfd6a649fe81ad960'),
        'dtbo': (8388608, '0d0f1e2f87e69c95b09c37e256ce7ec1fa3ee463200aae5d8676037b7fc9ea4d'),
        'vbmeta': (65536, '78ec4ec3b56653c4a2d9eea2bd9cd040c2c42c3247b38a0754a33d21bd601784'),
    },
    'SM-G975F': {
        'system': (5910773760, 'da102ed337545515e35f8c377d5c5bbbf8f1b2d5ff73324ddf1f4bfb9e439fed'),
        'vendor': (1153433600, 'c542e9649e7ad91761a3dac867a0bdf1da288af7854fa962be6c2b7149b58233'),
        'boot': (57671680, 'd9e019a4e4d67ef0990dc6fc8dbb9094c2068761f0d77694eba58f442302f3dd'),
        'dtb': (238908, '281b908f1049af0bfc4d795c52ba163c7710196380f9b147abb786ce06b58e9b'),
        'dtbo': (1807472, '1107472951e3ef5cc557dd5fc799dc3272e433df8ea23163866d9dbdf0abd31f'),
        'vbmeta': (65536, 'd7156b0b4d0d268517cbc73fe462e5992e0e567c1724d530dc56eb666bfa8651'),
    },
}

R37_R8_IMAGES = {
    'SM-G970F': {
        'system': (5916151808, '519ad7e123fc283cece4c213382ca3ad18d24f95ddfc4339350260f87476ee11'),
        'vendor': (1153433600, 'fa80bb4b6fd399c6460301ef5653ae667a73208b0be4dd778cc817dc0b7a346e'),
        'boot': (57671680, 'd90f5ccf69955a3a65dbd6a37c0dac7beea17ad04a26d15c4c6d80a1cd57a681'),
        'dtb': (238908, '281b908f1049af0bfc4d795c52ba163c7710196380f9b147abb786ce06b58e9b'),
        'dtbo': (1239124, '1b1f8ad98093d0a53b2a64dfb636a9a71634e2bd1444ddf7d88bdea3761b3c83'),
        'vbmeta': (65536, 'bfa63d23078f7b1b80d69304f2d90040df0b6335f2372a9ba343bb3618657118'),
    },
    'SM-G973F': {
        'system': (5916614656, '78245044d4276099b486ac889d12783c6688a64cc64c0a72d624d5a9b0075ca0'),
        'vendor': (1153433600, '583659c164a102d9d77795c2a299755ace15bfdfb082be090d398fa770289130'),
        'boot': (57671680, '5aad17f676658da63d93c529b12f1ba2b54b4b5124f1042c251d6902a8c2ee84'),
        'dtb': (8388608, '27b840720c0042cfab32210c5fbc41a0abb299885476d91bfd6a649fe81ad960'),
        'dtbo': (8388608, '0d0f1e2f87e69c95b09c37e256ce7ec1fa3ee463200aae5d8676037b7fc9ea4d'),
        'vbmeta': (65536, '78ec4ec3b56653c4a2d9eea2bd9cd040c2c42c3247b38a0754a33d21bd601784'),
    },
    'SM-G975F': {
        'system': (5916618752, '5a1b91ccc8cecb6ca761280bfa633e99d3eb727c569fa2b58425fd3ccacb622c'),
        'vendor': (1153433600, '2cca68638655a822a6987f741068f159d1b74901158b2c9e263cb4ad04030864'),
        'boot': (57671680, 'e8f3cda8b8c25d2c7454ce93159345ff6dcd1d8733461bf76ed36c71dbc7f9bb'),
        'dtb': (238908, '281b908f1049af0bfc4d795c52ba163c7710196380f9b147abb786ce06b58e9b'),
        'dtbo': (1807472, '1107472951e3ef5cc557dd5fc799dc3272e433df8ea23163866d9dbdf0abd31f'),
        'vbmeta': (65536, 'd7156b0b4d0d268517cbc73fe462e5992e0e567c1724d530dc56eb666bfa8651'),
    },
}

R37_R9_IMAGES = {
    'SM-G970F': {
        'system': (5763276800, 'eed4346f9eac19493dcd75ab72cedba91c1387b695b9f9314f669adca50110da'),
        'vendor': (1153433600, 'fa80bb4b6fd399c6460301ef5653ae667a73208b0be4dd778cc817dc0b7a346e'),
        'boot': (57671680, 'd90f5ccf69955a3a65dbd6a37c0dac7beea17ad04a26d15c4c6d80a1cd57a681'),
        'dtb': (238908, '281b908f1049af0bfc4d795c52ba163c7710196380f9b147abb786ce06b58e9b'),
        'dtbo': (1239124, '1b1f8ad98093d0a53b2a64dfb636a9a71634e2bd1444ddf7d88bdea3761b3c83'),
        'vbmeta': (65536, 'bfa63d23078f7b1b80d69304f2d90040df0b6335f2372a9ba343bb3618657118'),
    },
    'SM-G973F': {
        'system': (5763702784, '84a2df79c60bf7393ba3d5cd770ef34ce06c7c1fe4eddf15f34308536e2a97a6'),
        'vendor': (1153433600, '583659c164a102d9d77795c2a299755ace15bfdfb082be090d398fa770289130'),
        'boot': (57671680, '5aad17f676658da63d93c529b12f1ba2b54b4b5124f1042c251d6902a8c2ee84'),
        'dtb': (8388608, '27b840720c0042cfab32210c5fbc41a0abb299885476d91bfd6a649fe81ad960'),
        'dtbo': (8388608, '0d0f1e2f87e69c95b09c37e256ce7ec1fa3ee463200aae5d8676037b7fc9ea4d'),
        'vbmeta': (65536, '78ec4ec3b56653c4a2d9eea2bd9cd040c2c42c3247b38a0754a33d21bd601784'),
    },
    'SM-G975F': {
        'system': (5763702784, '54f6bc6e429efb47b359ea4d1760473c8e18d8a22baf929ab4527133f83a4988'),
        'vendor': (1153433600, '2cca68638655a822a6987f741068f159d1b74901158b2c9e263cb4ad04030864'),
        'boot': (57671680, 'e8f3cda8b8c25d2c7454ce93159345ff6dcd1d8733461bf76ed36c71dbc7f9bb'),
        'dtb': (238908, '281b908f1049af0bfc4d795c52ba163c7710196380f9b147abb786ce06b58e9b'),
        'dtbo': (1807472, '1107472951e3ef5cc557dd5fc799dc3272e433df8ea23163866d9dbdf0abd31f'),
        'vbmeta': (65536, 'd7156b0b4d0d268517cbc73fe462e5992e0e567c1724d530dc56eb666bfa8651'),
    },
}

KNOWN_VENDOR_HOTFIX_CIL_SHAS = (
    '4256de23a7d585b85accc48339096fce402b5b8f156d520d87e7ace5ed5fb9ad',
    '8a4d1af2ec5ed436d6fc39f9b37de04d730776c5a15af174f4bddeb41c6af153',
    'b4ee560d14b9143fe87809008639e3d2101a690a4b138fab8f81e79e2f7ced28',
    'da2f548dbc16d0a9f60587b830dceb8ec9ee6a0c0e229919b6acd77a2fec28e4',
    '02f6c5ae35e022b6b2fd4c3d49ec16d2e55a19b1c7a8a84e72e155c6a22400f1',
    '5ccbfdabe9a369d4b881b98c55954c35f916a9c0c511552a38d9f4ad1ddcd850',
)

SOURCES = {
    'v35-beta': IMAGES,
    'v35-r37-r1': R37_R1_IMAGES,
    'v35-r37-r3': R37_R3_IMAGES,
    'v35-r37-r4': R37_R4_IMAGES,
    'v35-r37-r5': R37_R5_IMAGES,
    'v35-r37-r6': R37_R6_IMAGES,
    'v35-r37-r7': R37_R7_IMAGES,
    'v35-r37-r8': R37_R8_IMAGES,
    'v35-r37-r9': R37_R9_IMAGES,
}


def _allowed_boots_for(model):
    from s10_boot_performance import ALLOWED_BOOT_SHAS_BY_MODEL
    return tuple(ALLOWED_BOOT_SHAS_BY_MODEL.get(model, ()))


def _extract_model_images(data):
    model = data.get('model')
    if not isinstance(model, str) or not model:
        raise ValueError('PACKAGE.json is missing model')
    images = data.get('images')
    if not isinstance(images, dict):
        raise ValueError(f'{model}: PACKAGE.json is missing images map')
    parsed = {}
    for part in ORDER:
        spec = images.get(part)
        if not isinstance(spec, dict):
            raise ValueError(f'{model}: PACKAGE.json is missing partition {part}')
        size = spec.get('bytes')
        if size is None:
            size = spec.get('size')
        sha = spec.get('sha256')
        if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
            raise ValueError(f'{model}: invalid byte size for {part}: {size!r}')
        if not isinstance(sha, str) or not SHA256_RE.fullmatch(sha):
            raise ValueError(f'{model}: invalid sha256 for {part}: {sha!r}')
        parsed[part] = (size, sha)
    return model, parsed


def register_source_from_package_json(path, source_id=None, registry=None):
    """Parse one PACKAGE.json or a directory of per-model PACKAGE.json files and register them."""
    target = Path(path)
    if not target.exists():
        raise FileNotFoundError(f'Upgrade source metadata not found: {target}')
    if target.is_dir():
        files = sorted(target.glob('*/PACKAGE.json'))
        if not files:
            files = sorted(target.glob('*/package.json'))
        if not files:
            raise ValueError(f'No per-model PACKAGE.json files found under {target}')
    else:
        files = [target]

    inferred_id = source_id
    model_map = {}
    for pkg_path in files:
        data = json.loads(pkg_path.read_text(encoding='utf-8'))
        model, parsed = _extract_model_images(data)
        if inferred_id is None:
            version = data.get('version')
            revision = data.get('packaging_revision') or data.get('revision')
            if isinstance(version, str) and version:
                if isinstance(revision, str) and revision and not version.endswith(f'-{revision}'):
                    inferred_id = f'{version}-{revision}'
                else:
                    inferred_id = version
        if model in model_map:
            raise ValueError(f'Duplicate model entry {model} while reading {target}')
        model_map[model] = parsed

    if not inferred_id or not SOURCE_ID_RE.fullmatch(inferred_id):
        raise ValueError(f'Invalid or missing source_id: {inferred_id!r}')
    dest = SOURCES if registry is None else registry
    merged = dict(dest.get(inferred_id, {}))
    merged.update(model_map)
    dest[inferred_id] = merged
    return inferred_id, merged


def resolve_sources(sources=('v35-beta',), registry=None):
    """Normalize a source specification (tuple, list, comma-string, or 'all') into ordered IDs."""
    table = SOURCES if registry is None else registry
    if isinstance(sources, str):
        raw = [item.strip() for item in sources.split(',') if item.strip()]
    else:
        raw = []
        for item in sources:
            if not isinstance(item, str):
                raise ValueError(f'Invalid upgrade source ID: {item!r}')
            for part in item.split(','):
                part = part.strip()
                if part:
                    raw.append(part)
    if not raw:
        raise ValueError('At least one upgrade source ID is required')
    resolved = []
    for item in raw:
        if item == 'all':
            for sid in table:
                if sid not in resolved:
                    resolved.append(sid)
            continue
        if not SOURCE_ID_RE.fullmatch(item):
            raise ValueError(f'Invalid upgrade source ID: {item!r}')
        if item not in table:
            raise ValueError(f'Unknown upgrade source: {item}')
        if item not in resolved:
            resolved.append(item)
    if not resolved:
        raise ValueError('No registered upgrade sources available')
    return tuple(resolved)


def source_contract(model, sources=('v35-beta',), include_allowed_boots=False, registry=None):
    """Render deterministic artisan/upgrade-sources.tsv bytes for one or more verified sources."""
    table = SOURCES if registry is None else registry
    resolved = resolve_sources(sources, registry=table)
    allowed_boots = _allowed_boots_for(model) if include_allowed_boots else ()
    lines = []
    for source_id in resolved:
        models_map = table[source_id]
        if model not in models_map:
            if resolved == ('v35-beta',):
                raise ValueError('No verified first-beta source for this model')
            raise ValueError(f'No verified {source_id} source for model {model}')
        parts = models_map[model]
        for name in ORDER:
            size, sha = parts[name]
            lines.append(f'{source_id}\t{name}\t{size}\t{sha}\n')
            if name == 'boot' and allowed_boots:
                emitted = {sha}
                for extra_sha in allowed_boots:
                    if extra_sha not in emitted:
                        emitted.add(extra_sha)
                        lines.append(f'{source_id}\tboot\t{size}\t{extra_sha}\n')
    return ''.join(lines).encode('ascii')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--list', action='store_true', help='List registered upgrade source IDs and models')
    parser.add_argument('--model', help='Emit artisan/upgrade-sources.tsv for this model (e.g. SM-G973F)')
    parser.add_argument('--sources', default='v35-beta', help='Comma-separated source IDs or "all"')
    parser.add_argument('--include-allowed-boots', action='store_true',
                        help='Include verified Magisk/KernelSU boot SHA-256s per source')
    parser.add_argument('--register-package-json', type=Path, action='append', default=[],
                        help='Load additional source hashes from a PACKAGE.json file or release directory')
    parser.add_argument('--source-id', help='Override inferred source ID when registering a single --register-package-json')
    parser.add_argument('--json', action='store_true', help='Emit structured JSON summary')
    args = parser.parse_args(argv)

    registry = {k: dict(v) for k, v in SOURCES.items()}
    for idx, pkg_path in enumerate(args.register_package_json):
        sid = args.source_id if idx == 0 and len(args.register_package_json) == 1 else None
        register_source_from_package_json(pkg_path, source_id=sid, registry=registry)

    if args.model:
        contract = source_contract(
            args.model,
            sources=args.sources,
            include_allowed_boots=args.include_allowed_boots,
            registry=registry,
        )
        if args.json:
            print(json.dumps({
                'model': args.model,
                'sources': list(resolve_sources(args.sources, registry=registry)),
                'include_allowed_boots': args.include_allowed_boots,
                'sha256': hashlib.sha256(contract).hexdigest(),
                'rows': len(contract.splitlines()),
            }, indent=2))
        else:
            sys.stdout.write(contract.decode('ascii'))
        return 0

    summary = {sid: sorted(models.keys()) for sid, models in registry.items()}
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
