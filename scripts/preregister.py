"""Print a prediction record without building a runner, importing a sandbox or evaluating a case."""

import json
import sys

from graft import cli, config, harness


def prediction(project, forecast, argv):
    if not forecast.strip() or argv[:2] != ["graft", "rebase"]:
        raise ValueError("supply a prediction followed by the exact graft rebase command")
    args = cli._parser().parse_args(argv[1:])
    if args.resume or args.abort or args.fetch is not None or args.cancel or args.runner == "modal":
        raise ValueError("use a fresh local rebase")
    table = project.raw.get("episodes", {})
    target = args.cascade[0] if args.cascade else args.target
    if not target or (args.target and target != args.target):
        raise ValueError("specify one target with --target or --cascade")
    state = {"target": target, "source": args.source or project.rebase.get("source"),
             "cascade": args.cascade[1] if args.cascade else project.rebase.get("cascade", table.get("cascade")),
             "preconditions": args.preconditions or project.rebase.get("preconditions", table.get("preconditions"))}
    genome = cli._load(project)
    held = harness.holdout(genome)
    if not held["episodes"]:
        raise ValueError("no held-out episodes")
    return {**held, "genome_sha256": genome.id, "harness_sha256": harness.snapshot(project, genome, state)["sha256"],
            "argv": argv, "prediction": forecast}


if __name__ == "__main__":
    try:
        if len(sys.argv) < 4:
            raise ValueError('usage: python -m scripts.preregister "forecast" graft rebase --target MODEL ...')
        print(json.dumps(prediction(config.load(), sys.argv[1], sys.argv[2:]), indent=2))
    except (*cli.ERRORS, ValueError) as err:
        raise SystemExit(str(err)) from err
