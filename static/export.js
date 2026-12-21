"use strict";

// ZIP (STORE): PNGs are already compressed; no external library or upload needed.
function createPngZip(entries) {
  const encoder = new TextEncoder();
  const local = [], central = [];
  let offset = 0, centralSize = 0;
  const crcTable = Array.from({ length: 256 }, (_, value) => {
    for (let bit = 0; bit < 8; bit++) value = (value >>> 1) ^ ((value & 1) ? 0xedb88320 : 0);
    return value >>> 0;
  });
  for (const entry of entries) {
    const name = encoder.encode(entry.name);
    const data = entry.data;
    let crc = 0xffffffff;
    for (const byte of data) crc = (crc >>> 8) ^ crcTable[(crc ^ byte) & 255];
    crc = (crc ^ 0xffffffff) >>> 0;
    const header = new Uint8Array(30 + name.length);
    const view = new DataView(header.buffer);
    view.setUint32(0, 0x04034b50, true);
    view.setUint16(4, 20, true);
    view.setUint16(6, 0x800, true);
    view.setUint16(12, 33, true);
    view.setUint32(14, crc, true);
    view.setUint32(18, data.length, true);
    view.setUint32(22, data.length, true);
    view.setUint16(26, name.length, true);
    header.set(name, 30);
    const directory = new Uint8Array(46 + name.length);
    const directoryView = new DataView(directory.buffer);
    directoryView.setUint32(0, 0x02014b50, true);
    directoryView.setUint16(4, 20, true);
    directoryView.setUint16(6, 20, true);
    directory.set(header.subarray(6, 28), 8);
    directoryView.setUint32(42, offset, true);
    directory.set(name, 46);
    local.push(header, data);
    central.push(directory);
    offset += header.length + data.length;
    centralSize += directory.length;
  }
  const end = new Uint8Array(22);
  const endView = new DataView(end.buffer);
  endView.setUint32(0, 0x06054b50, true);
  endView.setUint16(8, entries.length, true);
  endView.setUint16(10, entries.length, true);
  endView.setUint32(12, centralSize, true);
  endView.setUint32(16, offset, true);
  return new Blob([...local, ...central, end], { type: "application/zip" });
}

document.querySelector("#export-png-zip").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  const status = document.querySelector("#export-status");
  button.disabled = true;
  status.textContent = "PNG-Archiv wird erstellt …";
  try {
    const assets = await new Promise((resolve, reject) => {
      const request = indexedDB.open("asset-generator", 1);
      request.onupgradeneeded = () => request.result.createObjectStore("assets", { keyPath: "id" });
      request.onerror = () => reject(request.error);
      request.onblocked = () => reject(new Error("Browser-Speicher ist blockiert."));
      request.onsuccess = () => {
        const db = request.result;
        const transaction = db.transaction("assets", "readonly");
        const read = transaction.objectStore("assets").getAll();
        transaction.oncomplete = () => { db.close(); resolve(read.result); };
        transaction.onabort = transaction.onerror = () => { db.close(); reject(transaction.error); };
      };
    });
    const pngs = assets.filter((asset) => asset.kind === "2d" && asset.data instanceof Blob && asset.data.type === "image/png");
    if (!pngs.length) throw new Error("Noch keine gespeicherten PNG-Bilder. Erstelle zuerst einen Charakter oder Hintergrund.");
    if (pngs.length > 65535) throw new Error("Zu viele Bilder für ein einzelnes ZIP-Archiv.");
    const entries = await Promise.all(pngs.map(async (asset, index) => ({
      name: `${String(index + 1).padStart(3, "0")}-${(asset.name || "bild").replace(/[<>:"/\\|?*\x00-\x1f]/g, "_").replace(/\.png$/i, "")}.png`,
      data: new Uint8Array(await asset.data.arrayBuffer()),
    })));
    const url = URL.createObjectURL(createPngZip(entries));
    const link = document.createElement("a");
    link.href = url;
    link.download = "assetforge-2d-bilder.zip";
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
    status.textContent = `${entries.length} PNG-Bilder exportiert.`;
  } catch (error) {
    status.textContent = `Export fehlgeschlagen: ${error.message}`;
  } finally {
    button.disabled = false;
  }
});
