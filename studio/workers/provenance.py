"""External C2PA signing with independent asset and claim verification."""

import json
import os
import subprocess
from pathlib import Path


def _run(cmd):
    try:
        run = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError("C2PA signer or verification tool unavailable") from exc
    if run.returncode:
        # Signer stderr may include sensitive external implementation diagnostics.
        raise ValueError(
            "C2PA signing or verification failed. Check the operator signing service."
        )
    return run.stdout


def sign_delivery(
    media: Path, work: Path, version, hashes, *, includes_generated=False
):
    signer = os.getenv("STUDIO_C2PA_SIGNER")
    if not signer:
        return {"status": "unsigned", "reason": "External signer is not configured"}
    tool = os.getenv("STUDIO_C2PA_TOOL", "c2patool")
    signed = work / ("signed" + media.suffix)
    source_type = (
        "compositeWithTrainedAlgorithmicMedia" if includes_generated else "composite"
    )
    definition = {
        "claim_generator_info": [
            {"name": "Advertisement Agency Studio", "version": "0.1"}
        ],
        "title": media.name,
        "assertions": [
            {
                "label": "c2pa.actions.v2",
                "data": {
                    "actions": [
                        {
                            "action": "c2pa.created",
                            "digitalSourceType": "http://cv.iptc.org/newscodes/digitalsourcetype/"
                            + source_type,
                        }
                    ]
                },
            },
            {
                "label": "com.prometa.production.v1",
                "data": {"revision": version, "source_sha256": hashes},
            },
        ],
    }
    manifest = work / "c2pa-definition.json"
    manifest.write_text(json.dumps(definition), encoding="utf-8")
    _run(
        [
            tool,
            str(media),
            "--manifest",
            str(manifest),
            "--output",
            str(signed),
            "--signer-path",
            signer,
        ]
    )
    report = json.loads(_run([tool, str(signed), "--detailed"]))
    validation = (report.get("validation_results") or {}).get("activeManifest", {})
    ok = {s.get("code") for s in validation.get("success", [])}
    issues = {s.get("code") for s in validation.get("failure", [])}
    if not (
        "claimSignature.validated" in ok
        and any(
            c in ok for c in ("assertion.bmffHash.match", "assertion.dataHash.match")
        )
    ):
        raise ValueError(
            "The embedded C2PA claim signature or encoded media hash did not validate"
        )
    if issues - {"signingCredential.untrusted"}:
        raise ValueError("The embedded C2PA claim has validation failures")
    os.replace(signed, media)
    return {
        "status": "signed",
        "asset_hash_verified": True,
        "claim_signature_verified": True,
        "signer_trust": "trusted"
        if "signingCredential.trusted" in ok
        else "unestablished",
        "verification_codes": sorted(c for c in ok | issues if c),
    }
