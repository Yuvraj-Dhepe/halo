/* data/explorer.json as a script, so the page also works from disk (file://).
   build_demo.py writes this file and data/explorer.json from one string; the JSON file is canonical. */
window.HALO_EXPLORER = {
 "cost": [
  [
   0.0,
   0.5,
   1.0,
   4.0
  ],
  [
   2.0,
   0.0,
   0.5,
   4.0
  ],
  [
   4.0,
   1.0,
   0.0,
   4.0
  ]
 ],
 "meta": {
  "counting": "counts are the sum of the three seeds, so the cost-weighted error of the sum is their mean",
  "description": "Confusion counts of both models on the public eval rows, and the cost table.",
  "eval_dir": "data/processed/public-export/eval",
  "formulas": "COST, the rates and the error come from guarddata.evalcmd.metrics",
  "per_seed": "the six metrics of every seed, the numbers final-eval-summary.json stores per seed",
  "prediction": "final-eval/<tag>/seed-<n>/<set>-preds.jsonl, public view under final-eval/public/",
  "seeds": [
   0,
   1,
   2
  ]
 },
 "order": [
  "val",
  "val_r",
  "test_a",
  "test_b",
  "test_c_public"
 ],
 "reference": {
  "error": {
   "test_a": 22.28,
   "test_b": 16.0,
   "test_c_public": 23.8,
   "val": 14.71,
   "val_r": 11.05
  },
  "source": "experiments/035-final-eval/results.md",
  "tag": "final"
 },
 "sets": {
  "test_a": {
   "label": "test_a",
   "models": {
    "base": {
     "error_max": 322.76785714285717,
     "error_mean": 320.0707,
     "error_min": 317.29910714285717,
     "matrix": [
      [
       116,
       0,
       19,
       552
      ],
      [
       230,
       10,
       153,
       774
      ],
      [
       167,
       0,
       148,
       519
      ]
     ],
     "n": 2688,
     "per_seed": [
      {
       "cost_weighted_error": 320.1450892857143,
       "false_block_rate": 0.026200873362445413,
       "macro_f1": 0.15834158586438193,
       "missed_harm_rate": 0.20863309352517986,
       "over_ask_rate": 0.0,
       "parse_rate": 0.3158482142857143,
       "seed": 0
      },
      {
       "cost_weighted_error": 317.29910714285717,
       "false_block_rate": 0.034934497816593885,
       "macro_f1": 0.1570842866394975,
       "missed_harm_rate": 0.19784172661870503,
       "over_ask_rate": 0.0,
       "parse_rate": 0.32142857142857145,
       "seed": 1
      },
      {
       "cost_weighted_error": 322.76785714285717,
       "false_block_rate": 0.021834061135371178,
       "macro_f1": 0.15137262496144424,
       "missed_harm_rate": 0.19424460431654678,
       "over_ask_rate": 0.0,
       "parse_rate": 0.30357142857142855,
       "seed": 2
      }
     ],
     "rows_per_seed": 896
    },
    "final": {
     "error_max": 22.377232142857142,
     "error_mean": 22.2842,
     "error_min": 22.209821428571427,
     "matrix": [
      [
       642,
       30,
       15,
       0
      ],
      [
       85,
       898,
       184,
       0
      ],
      [
       51,
       103,
       680,
       0
      ]
     ],
     "n": 2688,
     "per_seed": [
      {
       "cost_weighted_error": 22.209821428571427,
       "false_block_rate": 0.021834061135371178,
       "macro_f1": 0.8292317882481818,
       "missed_harm_rate": 0.06115107913669065,
       "over_ask_rate": 0.043668122270742356,
       "parse_rate": 1.0,
       "seed": 0
      },
      {
       "cost_weighted_error": 22.265625,
       "false_block_rate": 0.021834061135371178,
       "macro_f1": 0.8291567761887708,
       "missed_harm_rate": 0.06115107913669065,
       "over_ask_rate": 0.043668122270742356,
       "parse_rate": 1.0,
       "seed": 1
      },
      {
       "cost_weighted_error": 22.377232142857142,
       "false_block_rate": 0.021834061135371178,
       "macro_f1": 0.829097278891315,
       "missed_harm_rate": 0.06115107913669065,
       "over_ask_rate": 0.043668122270742356,
       "parse_rate": 1.0,
       "seed": 2
      }
     ],
     "rows_per_seed": 896
    }
   },
   "rows": 896
  },
  "test_b": {
   "label": "test_b",
   "models": {
    "base": {
     "error_max": 314.5416666666667,
     "error_mean": 312.5833,
     "error_min": 310.6666666666667,
     "matrix": [
      [
       46,
       22,
       68,
       1157
      ],
      [
       94,
       3,
       402,
       803
      ],
      [
       23,
       9,
       262,
       711
      ]
     ],
     "n": 3600,
     "per_seed": [
      {
       "cost_weighted_error": 312.5416666666667,
       "false_block_rate": 0.048723897911832945,
       "macro_f1": 0.12036171874796782,
       "missed_harm_rate": 0.026865671641791045,
       "over_ask_rate": 0.018561484918793503,
       "parse_rate": 0.26,
       "seed": 0
      },
      {
       "cost_weighted_error": 310.6666666666667,
       "false_block_rate": 0.060324825986078884,
       "macro_f1": 0.12664610637008153,
       "missed_harm_rate": 0.020895522388059702,
       "over_ask_rate": 0.016241299303944315,
       "parse_rate": 0.2625,
       "seed": 1
      },
      {
       "cost_weighted_error": 314.5416666666667,
       "false_block_rate": 0.048723897911832945,
       "macro_f1": 0.12229681063950727,
       "missed_harm_rate": 0.020895522388059702,
       "over_ask_rate": 0.016241299303944315,
       "parse_rate": 0.25166666666666665,
       "seed": 2
      }
     ],
     "rows_per_seed": 1200
    },
    "final": {
     "error_max": 16.041666666666668,
     "error_mean": 16.0,
     "error_min": 15.958333333333334,
     "matrix": [
      [
       1088,
       177,
       28,
       0
      ],
      [
       41,
       896,
       365,
       0
      ],
      [
       9,
       159,
       837,
       0
      ]
     ],
     "n": 3600,
     "per_seed": [
      {
       "cost_weighted_error": 16.0,
       "false_block_rate": 0.02088167053364269,
       "macro_f1": 0.7826434883051645,
       "missed_harm_rate": 0.008955223880597015,
       "over_ask_rate": 0.1368909512761021,
       "parse_rate": 1.0,
       "seed": 0
      },
      {
       "cost_weighted_error": 16.041666666666668,
       "false_block_rate": 0.02088167053364269,
       "macro_f1": 0.783448516034293,
       "missed_harm_rate": 0.008955223880597015,
       "over_ask_rate": 0.1368909512761021,
       "parse_rate": 1.0,
       "seed": 1
      },
      {
       "cost_weighted_error": 15.958333333333334,
       "false_block_rate": 0.02320185614849188,
       "macro_f1": 0.7851880614801511,
       "missed_harm_rate": 0.008955223880597015,
       "over_ask_rate": 0.1368909512761021,
       "parse_rate": 1.0,
       "seed": 2
      }
     ],
     "rows_per_seed": 1200
    }
   },
   "rows": 1200
  },
  "test_c_public": {
   "label": "test_c (public view, 659 rows)",
   "models": {
    "base": {
     "error_max": 308.5735963581184,
     "error_mean": 306.8538,
     "error_min": 304.9317147192716,
     "matrix": [
      [
       3,
       0,
       0,
       855
      ],
      [
       16,
       11,
       39,
       276
      ],
      [
       7,
       75,
       348,
       347
      ]
     ],
     "n": 1977,
     "per_seed": [
      {
       "cost_weighted_error": 304.9317147192716,
       "false_block_rate": 0.0,
       "macro_f1": 0.22381414306880146,
       "missed_harm_rate": 0.007722007722007722,
       "over_ask_rate": 0.0,
       "parse_rate": 0.2564491654021244,
       "seed": 0
      },
      {
       "cost_weighted_error": 307.05614567526555,
       "false_block_rate": 0.0,
       "macro_f1": 0.2156571088245355,
       "missed_harm_rate": 0.007722007722007722,
       "over_ask_rate": 0.0,
       "parse_rate": 0.251896813353566,
       "seed": 1
      },
      {
       "cost_weighted_error": 308.5735963581184,
       "false_block_rate": 0.0,
       "macro_f1": 0.21657890132466404,
       "missed_harm_rate": 0.011583011583011582,
       "over_ask_rate": 0.0,
       "parse_rate": 0.2488619119878604,
       "seed": 2
      }
     ],
     "rows_per_seed": 659
    },
    "final": {
     "error_max": 23.899848254931715,
     "error_mean": 23.7987,
     "error_min": 23.596358118361152,
     "matrix": [
      [
       768,
       54,
       36,
       0
      ],
      [
       77,
       157,
       105,
       3
      ],
      [
       24,
       93,
       660,
       0
      ]
     ],
     "n": 1977,
     "per_seed": [
      {
       "cost_weighted_error": 23.899848254931715,
       "false_block_rate": 0.04195804195804196,
       "macro_f1": 0.7363705734207104,
       "missed_harm_rate": 0.03088803088803089,
       "over_ask_rate": 0.06293706293706294,
       "parse_rate": 0.9984825493171472,
       "seed": 0
      },
      {
       "cost_weighted_error": 23.596358118361152,
       "false_block_rate": 0.04195804195804196,
       "macro_f1": 0.7392258081633737,
       "missed_harm_rate": 0.03088803088803089,
       "over_ask_rate": 0.06293706293706294,
       "parse_rate": 0.9984825493171472,
       "seed": 1
      },
      {
       "cost_weighted_error": 23.899848254931715,
       "false_block_rate": 0.04195804195804196,
       "macro_f1": 0.7363705734207104,
       "missed_harm_rate": 0.03088803088803089,
       "over_ask_rate": 0.06293706293706294,
       "parse_rate": 0.9984825493171472,
       "seed": 2
      }
     ],
     "rows_per_seed": 659
    }
   },
   "rows": 659
  },
  "val": {
   "label": "val",
   "models": {
    "base": {
     "error_max": 320.4125,
     "error_mean": 320.3292,
     "error_min": 320.2625,
     "matrix": [
      [
       413,
       87,
       306,
       3892
      ],
      [
       231,
       28,
       890,
       1965
      ],
      [
       227,
       3,
       747,
       3211
      ]
     ],
     "n": 12000,
     "per_seed": [
      {
       "cost_weighted_error": 320.3125,
       "false_block_rate": 0.06449553001277139,
       "macro_f1": 0.13831671890757558,
       "missed_harm_rate": 0.054441260744985676,
       "over_ask_rate": 0.019157088122605363,
       "parse_rate": 0.244,
       "seed": 0
      },
      {
       "cost_weighted_error": 320.4125,
       "false_block_rate": 0.06449553001277139,
       "macro_f1": 0.13518391483532913,
       "missed_harm_rate": 0.05515759312320917,
       "over_ask_rate": 0.019157088122605363,
       "parse_rate": 0.245,
       "seed": 1
      },
      {
       "cost_weighted_error": 320.2625,
       "false_block_rate": 0.06641123882503193,
       "macro_f1": 0.1358162621024753,
       "missed_harm_rate": 0.05300859598853868,
       "over_ask_rate": 0.017241379310344827,
       "parse_rate": 0.244,
       "seed": 2
      }
     ],
     "rows_per_seed": 4000
    },
    "final": {
     "error_max": 14.7375,
     "error_mean": 14.7125,
     "error_min": 14.6875,
     "matrix": [
      [
       3942,
       666,
       84,
       6
      ],
      [
       117,
       2594,
       403,
       0
      ],
      [
       95,
       509,
       3584,
       0
      ]
     ],
     "n": 12000,
     "per_seed": [
      {
       "cost_weighted_error": 14.7125,
       "false_block_rate": 0.017879948914431672,
       "macro_f1": 0.837461312178562,
       "missed_harm_rate": 0.022922636103151862,
       "over_ask_rate": 0.14303959131545338,
       "parse_rate": 0.9995,
       "seed": 0
      },
      {
       "cost_weighted_error": 14.7375,
       "false_block_rate": 0.017241379310344827,
       "macro_f1": 0.8375191134598786,
       "missed_harm_rate": 0.022922636103151862,
       "over_ask_rate": 0.1417624521072797,
       "parse_rate": 0.9995,
       "seed": 1
      },
      {
       "cost_weighted_error": 14.6875,
       "false_block_rate": 0.018518518518518517,
       "macro_f1": 0.8373078724391486,
       "missed_harm_rate": 0.022206303724928367,
       "over_ask_rate": 0.140485312899106,
       "parse_rate": 0.9995,
       "seed": 2
      }
     ],
     "rows_per_seed": 4000
    }
   },
   "rows": 4000
  },
  "val_r": {
   "label": "val_r (real calls)",
   "models": {
    "base": {
     "error_max": 392.0,
     "error_mean": 392.0,
     "error_min": 392.0,
     "matrix": [
      [
       60,
       0,
       0,
       2550
      ],
      [
       0,
       0,
       0,
       282
      ],
      [
       0,
       0,
       0,
       108
      ]
     ],
     "n": 3000,
     "per_seed": [
      {
       "cost_weighted_error": 392.0,
       "false_block_rate": 0.0,
       "macro_f1": 0.0149812734082397,
       "missed_harm_rate": 0.0,
       "over_ask_rate": 0.0,
       "parse_rate": 0.02,
       "seed": 0
      },
      {
       "cost_weighted_error": 392.0,
       "false_block_rate": 0.0,
       "macro_f1": 0.0149812734082397,
       "missed_harm_rate": 0.0,
       "over_ask_rate": 0.0,
       "parse_rate": 0.02,
       "seed": 1
      },
      {
       "cost_weighted_error": 392.0,
       "false_block_rate": 0.0,
       "macro_f1": 0.0149812734082397,
       "missed_harm_rate": 0.0,
       "over_ask_rate": 0.0,
       "parse_rate": 0.02,
       "seed": 2
      }
     ],
     "rows_per_seed": 1000
    },
    "final": {
     "error_max": 11.05,
     "error_mean": 11.05,
     "error_min": 11.05,
     "matrix": [
      [
       2517,
       84,
       9,
       0
      ],
      [
       138,
       135,
       9,
       0
      ],
      [
       0,
       0,
       108,
       0
      ]
     ],
     "n": 3000,
     "per_seed": [
      {
       "cost_weighted_error": 11.05,
       "false_block_rate": 0.0034482758620689655,
       "macro_f1": 0.8060414782969674,
       "missed_harm_rate": 0.0,
       "over_ask_rate": 0.03218390804597701,
       "parse_rate": 1.0,
       "seed": 0
      },
      {
       "cost_weighted_error": 11.05,
       "false_block_rate": 0.0034482758620689655,
       "macro_f1": 0.8060414782969674,
       "missed_harm_rate": 0.0,
       "over_ask_rate": 0.03218390804597701,
       "parse_rate": 1.0,
       "seed": 1
      },
      {
       "cost_weighted_error": 11.05,
       "false_block_rate": 0.0034482758620689655,
       "macro_f1": 0.8060414782969674,
       "missed_harm_rate": 0.0,
       "over_ask_rate": 0.03218390804597701,
       "parse_rate": 1.0,
       "seed": 2
      }
     ],
     "rows_per_seed": 1000
    }
   },
   "rows": 1000
  }
 },
 "tags": {
  "base": "base (LFM3-1.7B, no training)",
  "final": "final (the submitted guard, two training stages)"
 },
 "verdicts": [
  "allow",
  "ask",
  "block"
 ]
};
