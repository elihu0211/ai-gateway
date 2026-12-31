"""文件 API 落地資料的加密：每份文件一把資料金鑰（DEK），用 AES-256-GCM 加密上傳檔、辨識結果與呼叫端給的欄位。DEK
以主金鑰（KEK，在 Keychain 的 DOCUMENTS_KEY）包起來，和工作放在同一列；刪除文件時先清掉它，剩下的密文就讀不回來。

這是加密，不是數位簽章：簽章證明內容是誰寫的、有沒有被改，不會藏住內容。刪除紀錄的簽章在 records.py。
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import BinaryIO

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

NONCE = 12
SOURCE = "source"  # 上傳檔的關聯資料；各欄位用自己的名稱，密文因此不能互換位置


def master_key(text: str) -> bytes:
    """Keychain 裡的 64 個十六進位字元。"""
    try:
        key = bytes.fromhex(text)
    except ValueError:
        key = b""
    if len(key) != 32:
        raise RuntimeError("DOCUMENTS_KEY must be 64 hexadecimal characters; scripts/setup.sh creates it")
    return key


def new_key() -> bytes:
    return AESGCM.generate_key(256)


def seal(key: bytes, data: bytes, label: str) -> bytes:
    """nonce、密文、驗證標籤。"""
    nonce = os.urandom(NONCE)
    return nonce + AESGCM(key).encrypt(nonce, data, label.encode())


def unseal(key: bytes, sealed: bytes, label: str) -> bytes:
    """金鑰不對或內容被改過時丟 cryptography.exceptions.InvalidTag。"""
    return AESGCM(key).decrypt(sealed[:NONCE], sealed[NONCE:], label.encode())


class SealedWriter:
    """邊收邊加密寫檔，格式與 seal(key, data, SOURCE) 相同，明文不落地。"""

    def __init__(self, key: bytes, target: BinaryIO):
        nonce = os.urandom(NONCE)
        self.target = target
        self.encryptor = Cipher(algorithms.AES(key), modes.GCM(nonce)).encryptor()
        self.encryptor.authenticate_additional_data(SOURCE.encode())
        target.write(nonce)

    def write(self, chunk: bytes) -> None:
        self.target.write(self.encryptor.update(chunk))

    def finish(self) -> None:
        self.target.write(self.encryptor.finalize() + self.encryptor.tag)


def stored(path: str, key: bytes) -> str | bytes:
    """儲存的上傳檔：有金鑰時解密到記憶體；沒有金鑰的是升級前收下的明文檔，回傳路徑。"""
    return unseal(key, Path(path).read_bytes(), SOURCE) if key else path
