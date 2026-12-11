from eval.rag_eval import run_rag_evaluation


def test_rag_evaluation_passes_golden_suite():
    report = run_rag_evaluation()
    assert report["retrieval_recall"] == 1.0
    assert report["refusal_accuracy"] == 1.0
    assert report["overall_pass_rate"] == 1.0
    assert len(report["cases"]) == 5
