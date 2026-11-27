from collections import defaultdict


def bench_assignments(result):
    queues = defaultdict(list)
    routine = []
    for row in result["rows"]:
        if row["status"] == "flagged":
            queues[row["decision"]].append({
                "sample_id": row["sample_id"], "batch": row["batch"], "margin": row["margin"],
            })
        else:
            routine.append(row["sample_id"])
    return {"retest_queues": dict(queues), "routine_samples": routine, "score_threshold": result["threshold"]}
