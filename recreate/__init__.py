"""The commands the recording-to-game skill runs: the build pipeline, from a gameplay video to a checked game folder.

    python -m recreate doctor                         what this machine can do
    python -m recreate init NAME                      work/NAME/recreate.toml: the footage and every choice, to fill in
    python -m recreate check NAME                     what that file and this machine still lack
    python -m recreate prepare NAME                   (or SOURCE --name NAME [--start S --end E] [--brief TEXT|@FILE])
    python -m recreate look NAME TOOL [JSON]          the footage analysis tools (the Video Agent's own)
    python -m recreate analyze NAME [--wiki] [--tripo] ...   the Video Agent writes the contract
    python -m recreate build NAME [--tripo] [--reconstruct first|third] ...   Agent Build
    python -m recreate continue NAME                  another round of the same build
    python -m recreate status NAME | cancel NAME
    python -m recreate deliver NAME                   the checks, then work/NAME/delivery/

Each recreation's own notes live in work/NAME/project.json; the pipeline's task is under dataset/task/ and its runs
under runs/, where the benchmark keeps them.
"""
