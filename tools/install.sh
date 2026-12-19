#!/bin/bash
set -euo pipefail

FW_PATH="/lib/firmware/qcom/sc8280xp/radxa/dragon-q8b/qcadsp8280.mbn"
KVER="$(uname -r)"
INITRD="/boot/initrd.img-${KVER}"
BACKUP_DIR="/var/backups/q8b-adsp-fanmod"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
ORIG_SHA="dee099c47bbf3e2b477200d541832cc251b532b8b55517a85de7154bf80cb2b8"

if [ "$(id -u)" -ne 0 ]; then
  echo "Run as root: sudo $0 $*" >&2
  exit 1
fi

mkdir -p "$BACKUP_DIR"

if [ ! -f "$BACKUP_DIR/qcadsp8280.mbn.orig" ]; then
  CUR_SHA="$(sha256sum "$FW_PATH" | awk '{print $1}')"
  if [ "$CUR_SHA" != "$ORIG_SHA" ]; then
    echo "ERROR: $FW_PATH SHA-256 ($CUR_SHA) is not stock 0.2.44 ($ORIG_SHA) and no backup exists." >&2
    exit 1
  fi
  cp -a "$FW_PATH" "$BACKUP_DIR/qcadsp8280.mbn.orig"
fi

if [ ! -f "$BACKUP_DIR/initrd.img-${KVER}.orig" ]; then
  cp -a "$INITRD" "$BACKUP_DIR/initrd.img-${KVER}.orig"
fi

OUT_TMP="$BACKUP_DIR/qcadsp8280-patched.mbn"
python3 "$SCRIPT_DIR/q8b_fanmod.py" patch -i "$BACKUP_DIR/qcadsp8280.mbn.orig" -o "$OUT_TMP" "$@"
python3 "$SCRIPT_DIR/q8b_fanmod.py" verify "$OUT_TMP"

install -m 0644 -o root -g root "$OUT_TMP" "${FW_PATH}.new"
mv "${FW_PATH}.new" "$FW_PATH"

cat > "$BACKUP_DIR/restore.sh" <<RESTORE
#!/bin/bash
set -euo pipefail
install -m 0644 -o root -g root "$BACKUP_DIR/qcadsp8280.mbn.orig" "$FW_PATH"
cp -a "$BACKUP_DIR/initrd.img-${KVER}.orig" "$INITRD"
sync
echo "Restored original qcadsp8280.mbn and initrd.img-${KVER}. Reboot to apply."
sha256sum "$FW_PATH" "$INITRD"
RESTORE
chmod 0755 "$BACKUP_DIR/restore.sh"

update-initramfs -u -k "$KVER"
sync
sha256sum "$FW_PATH" "$INITRD"
echo "Done. Reboot to activate the patched ADSP firmware."
