from utils.paths import output_name


def plan(sources):
    return {source: output_name(source, "-min") for source in sources}
