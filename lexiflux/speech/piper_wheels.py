# SHA-256 of every pinned wheel PyPI publishes for CPython 3.13 on macOS, glibc Linux and
# Windows x86_64, read from PyPI's JSON API; pip installs the runtime only from these files.
WHEEL_HASHES = {
    "piper-tts==1.8.0": (
        "98c7dd791b2be0f8732e5c9cefd86c54200ac0360e43c643c937bf18ac0e941a",  # macOS 10+ x86_64
        "33e7425933e9290fe651ae127916ed1ca6104cfa3d94e9049295dd3a5c449382",  # macOS 11+ arm64
        "3f60c1917de6d8e8033f395878ad3f88f6dfee88a8b05f98971a275f76a38484",  # Linux aarch64
        "25b4d3f31ff70c8fa7151908e00aaa5650cbdf16bca8fcf21299f3941b89a7d3",  # Linux x86_64
        "5da9bfdb05dfe15da3536859d422e605483ffa6d2b3ec2c5b9593bae6b5aa6a4",  # Windows x86_64
    ),
    "onnxruntime==1.31.0": (
        "0ba02a44acb6203040354d9a1f160e3f37a43feac7bb05caa3e0ea545efed505",  # macOS 14+ arm64
        "ad663106f6eeff3d454f24a786450459d07f30e74863851104fc1b8b3f368127",  # Linux aarch64
        "37fd78cee5160c7a43a1730ccb3682ffd880af9c9e80385d625c0c2f8b125809",  # Linux x86_64
        "73e0165d58ece068c2a8a1c477c90b38e5a8adbbd399fdfdfd4bd79cbc28ff8d",  # Windows x86_64
    ),
    "flatbuffers==25.12.19": (
        "7634f50c427838bb021c2d66a3d1168e9d199b0607e6329399f04846d42e20b4",  # any platform
    ),
    "numpy==2.5.4": (
        "2377da2dd3ba2c1200956acbab2a358c83b8e1f8531191672d1cd6ad83250d53",  # macOS 10+ x86_64
        "7415db95818b39ec475a5eea54d9e3b6bc83e3912158e46da3438cdce399804d",  # macOS 11+ arm64
        "6d6a71b9d9a97c03633aa12565ef2825ffa036cc1d99cfd50dacf0f128af4fe2",  # macOS 14+ arm64
        "d8200f16437b289a5bb927c6e184eccc3e8389bc0070fea4cd5b9e13c1757959",  # macOS 14+ x86_64
        "1c2e71b04c6cad90026e544501bbe0ab9290fa8a4d845e7e8c0d124fb429c988",  # Linux aarch64
        "6ffa07666f8da0eef81d149934a626d0d95fbd6838432a33e66245423a9062c0",  # Linux x86_64
        "8b4d2fd2d34e5f8c9235ee787de5631a37a28402b15cb80814df973d2be54129",  # Windows x86_64
    ),
    "packaging==25.0": (
        "29572ef2b1f17581046b3a2227d5c611fb25ec70ca1ba8554b24b0e69331a484",  # any platform
    ),
    "pathvalidate==3.3.1": (
        "5263baab691f8e1af96092fa5137ee17df5bdfbd6cff1fcac4d6ef4bc2e1735f",  # any platform
    ),
    "protobuf==7.36.2": (
        "cbc70b17ee27e28894c7fee8bb04be1abead49e936bc70eb60052531eee2079e",  # macOS 10+ universal2
        "e11e1f0180583a2af89db6a2ecd9e8dc40aa6d2988ca175bfd0e6d12ea72d74e",  # Linux aarch64
        "89f23aa53c24553a2416fd4fd1ec06f74fa42b14b546d8883128813f775bbfd2",  # Linux x86_64
        "a300819d441e078a5608c0d3c709796bb548136058fda017ae51d425b44fd353",  # Windows x86_64
        "bdb3a345d48db958e6ce1f18e508beb0cc981d64f24088427549c866cd039f1e",  # any platform
    ),
}
