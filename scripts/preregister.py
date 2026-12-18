"""Print a prediction record without building a runner, importing a sandbox or evaluating a case."""

import contextlib
import io
import json
import sys

from graft import cli, config, harness


def invocation(argv):
    """Parse, never execute. The generator and the CI validator must agree on every spelling of a flag."""
    if (not isinstance(argv, list) or not all(isinstance(s, str) and s for s in argv)
            or argv[:2] != ["graft", "rebase"]):
        raise ValueError("supply the exact graft rebase command")
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            args = cli._parser().parse_args(argv[1:])
    except SystemExit as exc:  # Help must not exit the validator successfully.
        raise ValueError("invalid rebase command, see graft rebase --help") from exc
    if (args.sequential_domains is not None or args.adapter_out is not None
            or any(getattr(args, key) is not None for key in ("epochs", "rank", "lr", "max_length", "kl_weight"))):
        raise ValueError("sequential training options are not valid for a blind evaluation")
    if args.resume or args.abort or args.fetch is not None or args.cancel or args.runner != "local" or args.gpu:
        raise ValueError("use a fresh local rebase")
    if args.source:
        raise ValueError("use recorded references, a live source would also see the holdout")
    target = args.cascade[0] if args.cascade else args.target
    if not target or (args.target and target != args.target) or (args.cascade and target == args.cascade[1]):
        raise ValueError("specify one target with --target or --cascade")
    if args.ladder == "zero-shot":
        return args, target, "zero-shot"
    if args.ladder == "prompt" and args.skip_raw and args.rounds == 1:
        return args, target, "prompt round 1"
    raise ValueError("use --ladder zero-shot or --ladder prompt --skip-raw --rounds 1 for one target stage")


def prediction(project, forecast, argv):
    if not forecast.strip():
        raise ValueError("supply a prediction followed by the exact graft rebase command")
    args, target, _ = invocation(argv)
    if project.rebase.get("source"):
        raise ValueError("use recorded references, a live source would also see the holdout")
    table = project.raw.get("episodes", {})
    state = {"target": target, "source": None,
             "cascade": args.cascade[1] if args.cascade else project.rebase.get("cascade", table.get("cascade")),
             "preconditions": args.preconditions or project.rebase.get("preconditions", table.get("preconditions"))}
    if state["cascade"] == target:
        raise ValueError("a cascade needs two different models")
    genome = cli._load(project)
    held = harness.holdout(genome)
    if not held["episodes"]:
        raise ValueError("no held-out episodes")
    return {**held, "genome_sha256": genome.id, "harness_sha256": harness.snapshot(project, genome, state)["sha256"],
            "config_sha256": harness.config_digest(project), "argv": argv, "prediction": forecast}


if __name__ == "__main__":
    try:
        if len(sys.argv) < 4:
            raise ValueError('usage: python -m scripts.preregister "forecast" graft rebase --target MODEL ...')
        print(json.dumps(prediction(config.load(), sys.argv[1], sys.argv[2:]), indent=2))
    except (*cli.ERRORS, ValueError) as err:
        raise SystemExit(str(err)) from err
