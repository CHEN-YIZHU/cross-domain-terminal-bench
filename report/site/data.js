window.benchmarkData = {
  "matchedComplete": true,
  "cohorts": {
    "nicer-matched": {
      "title": "NICER · 同条件对照",
      "rows": [
        {
          "id": "rfDmWjP",
          "model": "DeepSeek 1017",
          "reward": 1,
          "passed": 18,
          "expected": 18,
          "p2p": null,
          "p2pExpected": null,
          "groups": {
            "format": true,
            "selection": true,
            "clock": true,
            "period_search": true,
            "counts": true,
            "exposure": true
          },
          "seconds": 1244,
          "note": ""
        },
        {
          "id": "owbGgTt",
          "model": "DeepSeek 1017",
          "reward": 1,
          "passed": 18,
          "expected": 18,
          "p2p": null,
          "p2pExpected": null,
          "groups": {
            "format": true,
            "selection": true,
            "clock": true,
            "period_search": true,
            "counts": true,
            "exposure": true
          },
          "seconds": 1406,
          "note": ""
        },
        {
          "id": "kPBJC2s",
          "model": "GPT-6.1 Sol",
          "reward": 1,
          "passed": 18,
          "expected": 18,
          "p2p": null,
          "p2pExpected": null,
          "groups": {
            "format": true,
            "selection": true,
            "clock": true,
            "period_search": true,
            "counts": true,
            "exposure": true
          },
          "seconds": 694,
          "note": ""
        },
        {
          "id": "kvsZHMQ",
          "model": "GPT-6.1 Sol",
          "reward": 1,
          "passed": 18,
          "expected": 18,
          "p2p": null,
          "p2pExpected": null,
          "groups": {
            "format": true,
            "selection": true,
            "clock": true,
            "period_search": true,
            "counts": true,
            "exposure": true
          },
          "seconds": 1011,
          "note": ""
        }
      ],
      "invalid": 0,
      "software": false
    },
    "nicer-later": {
      "title": "NICER · 后续 GPT-6.2 批次",
      "rows": [
        {
          "id": "aZmg3yu",
          "model": "DeepSeek 1017",
          "reward": 0,
          "passed": null,
          "expected": 18,
          "p2p": null,
          "p2pExpected": null,
          "groups": {
            "submission": false
          },
          "seconds": 1511,
          "note": "未交付，未执行科学检查"
        },
        {
          "id": "MShjVRv",
          "model": "DeepSeek 1017",
          "reward": 1,
          "passed": 18,
          "expected": 18,
          "p2p": null,
          "p2pExpected": null,
          "groups": {
            "format": true,
            "selection": true,
            "clock": true,
            "period_search": true,
            "counts": true,
            "exposure": true
          },
          "seconds": 1219,
          "note": ""
        },
        {
          "id": "AdkjfsB",
          "model": "GPT-6.2 Sol",
          "reward": 1,
          "passed": 18,
          "expected": 18,
          "p2p": null,
          "p2pExpected": null,
          "groups": {
            "format": true,
            "selection": true,
            "clock": true,
            "period_search": true,
            "counts": true,
            "exposure": true
          },
          "seconds": 364,
          "note": ""
        }
      ],
      "invalid": 5,
      "software": false
    },
    "nicer-primary": {
      "title": "NICER · 初版排查",
      "rows": [
        {
          "id": "xwErP9B",
          "model": "DeepSeek 1017",
          "reward": 0,
          "passed": 16,
          "expected": 18,
          "p2p": null,
          "p2pExpected": null,
          "groups": {
            "format": true,
            "selection": true,
            "clock": false,
            "period_search": true,
            "counts": true,
            "exposure": false
          },
          "seconds": 1006,
          "note": ""
        },
        {
          "id": "Jpjg5wP",
          "model": "DeepSeek 1017",
          "reward": 1,
          "passed": 18,
          "expected": 18,
          "p2p": null,
          "p2pExpected": null,
          "groups": {
            "format": true,
            "selection": true,
            "clock": true,
            "period_search": true,
            "counts": true,
            "exposure": true
          },
          "seconds": 1549,
          "note": ""
        }
      ],
      "invalid": 2,
      "software": false
    },
    "nicer-ernie": {
      "title": "NICER · Ernie 补充",
      "rows": [
        {
          "id": "HqXHznT",
          "model": "Ernie 5.5 Flash",
          "reward": 0,
          "passed": 6,
          "expected": 18,
          "p2p": null,
          "p2pExpected": null,
          "groups": {
            "format": true,
            "selection": true,
            "clock": false,
            "period_search": false,
            "counts": false,
            "exposure": false
          },
          "seconds": 652,
          "note": ""
        },
        {
          "id": "bLuQHNF",
          "model": "Ernie 5.5 Flash",
          "reward": 0,
          "passed": null,
          "expected": 18,
          "p2p": null,
          "p2pExpected": null,
          "groups": {
            "submission": false
          },
          "seconds": 1071,
          "note": "未交付，未执行科学检查"
        }
      ],
      "invalid": 1,
      "software": false
    },
    "nicer-phase": {
      "title": "NICER · 多观测候选 mini-SWE",
      "rows": [
        {
          "id": "UR3exwg",
          "model": "GPT-6.2 Sol",
          "reward": 1,
          "passed": 39,
          "expected": 39,
          "groups": {
            "format": true,
            "parameters": true,
            "selection": true,
            "clock": true,
            "diagnostics": true,
            "coherence": true,
            "holdout": true
          },
          "seconds": 403,
          "note": ""
        },
        {
          "id": "8TvQWPY",
          "model": "GPT-6.2 Sol",
          "reward": 1,
          "passed": 39,
          "expected": 39,
          "groups": {
            "format": true,
            "parameters": true,
            "selection": true,
            "clock": true,
            "diagnostics": true,
            "coherence": true,
            "holdout": true
          },
          "seconds": 785,
          "note": ""
        }
      ],
      "invalid": 3,
      "complete": false,
      "software": false
    },
    "fsspec-pilot": {
      "title": "fsspec · 64 轮预算基线",
      "rows": [
        {
          "id": "sCaXujN",
          "model": "GPT-6.2 Sol",
          "reward": 0,
          "passed": 39,
          "expected": 39,
          "p2p": 1156,
          "p2pExpected": 1160,
          "seconds": 1183,
          "groups": {
            "batch_resource_cleanup": true,
            "block_fetch_bounds": true,
            "bounded_remove": true,
            "deep_archive_paths": true,
            "delimiter_split": true,
            "directory_pruning": true,
            "mmap_release": true,
            "noop_move": true,
            "pathlike_directory": true,
            "pathlike_download": true,
            "persistent_eviction": true,
            "read_after_eof": true,
            "tar_links": true,
            "tar_ownership": true,
            "transaction_mode": true,
            "wrapper_writes": true,
            "zip_write_modes": true
          },
          "note": "旧版 F2P 38/39，表内为原补丁在修订版的复判"
        },
        {
          "id": "pkZQCiB",
          "model": "DeepSeek 1017",
          "reward": 0,
          "passed": 0,
          "expected": 39,
          "p2p": 1160,
          "p2pExpected": 1160,
          "seconds": 404,
          "groups": {
            "batch_resource_cleanup": false,
            "block_fetch_bounds": false,
            "bounded_remove": false,
            "deep_archive_paths": false,
            "delimiter_split": false,
            "directory_pruning": false,
            "mmap_release": false,
            "noop_move": false,
            "pathlike_directory": false,
            "pathlike_download": false,
            "persistent_eviction": false,
            "read_after_eof": false,
            "tar_links": false,
            "tar_ownership": false,
            "transaction_mode": false,
            "wrapper_writes": false,
            "zip_write_modes": false
          },
          "note": ""
        },
        {
          "id": "RpNJi2n",
          "model": "DeepSeek 1017",
          "reward": 0,
          "passed": 0,
          "expected": 39,
          "p2p": 1160,
          "p2pExpected": 1160,
          "seconds": 485,
          "groups": {
            "batch_resource_cleanup": false,
            "block_fetch_bounds": false,
            "bounded_remove": false,
            "deep_archive_paths": false,
            "delimiter_split": false,
            "directory_pruning": false,
            "mmap_release": false,
            "noop_move": false,
            "pathlike_directory": false,
            "pathlike_download": false,
            "persistent_eviction": false,
            "read_after_eof": false,
            "tar_links": false,
            "tar_ownership": false,
            "transaction_mode": false,
            "wrapper_writes": false,
            "zip_write_modes": false
          },
          "note": ""
        }
      ],
      "invalid": 2,
      "software": true
    },
    "fsspec-matched": {
      "title": "fsspec · mini-SWE-agent",
      "rows": [
        {
          "id": "s4AEhoC",
          "model": "GPT-6.2 Sol",
          "reward": 0,
          "passed": 38,
          "expected": 39,
          "p2p": 1159,
          "p2pExpected": 1160,
          "seconds": 1707,
          "groups": {
            "batch_resource_cleanup": true,
            "block_fetch_bounds": true,
            "bounded_remove": true,
            "deep_archive_paths": true,
            "delimiter_split": true,
            "directory_pruning": true,
            "mmap_release": true,
            "noop_move": true,
            "pathlike_directory": true,
            "pathlike_download": true,
            "persistent_eviction": false,
            "read_after_eof": false,
            "tar_links": true,
            "tar_ownership": true,
            "transaction_mode": true,
            "wrapper_writes": true,
            "zip_write_modes": true
          },
          "note": ""
        },
        {
          "id": "sWFfmDy",
          "model": "GPT-6.2 Sol",
          "reward": 0,
          "passed": 39,
          "expected": 39,
          "p2p": 1159,
          "p2pExpected": 1160,
          "seconds": 3881,
          "groups": {
            "batch_resource_cleanup": true,
            "block_fetch_bounds": true,
            "bounded_remove": true,
            "deep_archive_paths": true,
            "delimiter_split": true,
            "directory_pruning": true,
            "mmap_release": true,
            "noop_move": true,
            "pathlike_directory": true,
            "pathlike_download": true,
            "persistent_eviction": false,
            "read_after_eof": true,
            "tar_links": true,
            "tar_ownership": true,
            "transaction_mode": true,
            "wrapper_writes": true,
            "zip_write_modes": true
          },
          "note": ""
        },
        {
          "id": "NZjkQyT",
          "model": "DeepSeek 1017",
          "reward": 0,
          "passed": 0,
          "expected": 39,
          "p2p": 1160,
          "p2pExpected": 1160,
          "seconds": 5242,
          "groups": {
            "batch_resource_cleanup": false,
            "block_fetch_bounds": false,
            "bounded_remove": false,
            "deep_archive_paths": false,
            "delimiter_split": false,
            "directory_pruning": false,
            "mmap_release": false,
            "noop_move": false,
            "pathlike_directory": false,
            "pathlike_download": false,
            "persistent_eviction": false,
            "read_after_eof": false,
            "tar_links": false,
            "tar_ownership": false,
            "transaction_mode": false,
            "wrapper_writes": false,
            "zip_write_modes": false
          },
          "note": "已用尽 1,000 步预算"
        },
        {
          "id": "pUmews4",
          "model": "DeepSeek 1017",
          "reward": 0,
          "passed": 0,
          "expected": 39,
          "p2p": 1160,
          "p2pExpected": 1160,
          "seconds": 4728,
          "groups": {
            "batch_resource_cleanup": false,
            "block_fetch_bounds": false,
            "bounded_remove": false,
            "deep_archive_paths": false,
            "delimiter_split": false,
            "directory_pruning": false,
            "mmap_release": false,
            "noop_move": false,
            "pathlike_directory": false,
            "pathlike_download": false,
            "persistent_eviction": false,
            "read_after_eof": false,
            "tar_links": false,
            "tar_ownership": false,
            "transaction_mode": false,
            "wrapper_writes": false,
            "zip_write_modes": false
          },
          "note": "已用尽 1,000 步预算"
        }
      ],
      "invalid": 0,
      "software": true
    }
  }
};
