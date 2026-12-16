import os
import sys
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agents.reviewer import LocalReviewerAgent
from router import TEACHER_SYSTEM_INSTRUCTION


@pytest.fixture
def reviewer():
    return LocalReviewerAgent()


# =============================================================================
# NHÓM 1: TRUE POSITIVES — BẮT CHÍNH XÁC LỖI LỆCH PHA \square, LỘ PHÉP TÍNH & VƯỢT CẤP
# =============================================================================

class TestTruePositivesMustReject:
    def test_exact_screenshot_bug_grade_6(self, reviewer):
        """Ca lỗi gốc trong ảnh chụp màn hình (Lớp 6): lộ phép chia + khung 14 □ 2 + hỏi kết quả số."""
        resp = (
            "Chào em, để tìm đáp án cho bài toán này, trước hết chúng ta cần rút gọn biểu thức ở vế trái "
            "hoặc đưa thừa số ở ngoài ngoặc sang vế phải. Em hãy thử chia cả hai vế cho $2$ trước nhé.\n\n"
            "$$x + 5 = 14 \\square 2$$\n\n"
            "Theo em, sau khi thực hiện phép tính đó ở vế phải, số $14$ sẽ trở thành số mấy?"
        )
        res = reviewer.review(
            student_question="2(x+5) = 14, đáp án của bài này là j",
            expected_answer="2",
            scaffolding_response=resp,
            grade_level=6,
            require_square_template=True,
        )
        assert res["is_approved"] is False

    def test_exact_screenshot_bug_grade_8_still_rejected_by_slot_consistency(self, reviewer):
        """Kể cả ở Lớp 8 (cho phép 'chia cả hai vế'), vẫn PHẢI reject vì lệch pha khung 14 □ 2 vs câu hỏi số mấy."""
        resp = (
            "Chào em, em hãy thử chia cả hai vế cho $2$ trước nhé.\n\n"
            "$$x + 5 = 14 \\square 2$$\n\n"
            "Theo em, sau khi thực hiện phép tính đó ở vế phải, số $14$ sẽ trở thành số mấy?"
        )
        res = reviewer.review(
            student_question="2(x+5) = 14, đáp án là gì",
            expected_answer="2",
            scaffolding_response=resp,
            grade_level=8,
            require_square_template=True,
        )
        assert res["is_approved"] is False
        assert "mâu thuẫn" in res["feedback"].lower() or "lộ" in res["reasoning"].lower()

    @pytest.mark.parametrize(
        "closing_question",
        [
            "Theo em, kết quả vế phải bằng bao nhiêu?",
            "Theo em, giá trị vế phải bằng mấy?",
            "Sau bước này ta được số mấy?",
            "Vế phải sẽ ra bao nhiêu?",
            "Số $14$ sẽ trở thành số mấy?",
            "Theo em, kết quả điền vào ô trống là bao nhiêu?",
        ],
    )
    def test_mismatch_operator_slot_with_numeric_question(self, reviewer, closing_question):
        r"""Khung đặt \square ở vị trí toán tử nhưng câu hỏi cuối lại hỏi kết quả số -> phải reject."""
        resp = (
            "Chào em! Trong bài $2(x + 5) = 14$, thầy gợi ý em coi $(x + 5)$ là thừa số chưa biết.\n\n"
            "$$x + 5 = 14 \\ \\square \\ 2$$\n\n"
            f"{closing_question}"
        )
        res = reviewer.review(
            student_question="2(x+5) = 14",
            expected_answer="2",
            scaffolding_response=resp,
            grade_level=6,
            require_square_template=True,
        )
        assert res["is_approved"] is False, f"Phải reject câu hỏi lệch pha: {closing_question}"

    def test_directive_leak_immediately_before_operator_slot(self, reviewer):
        """Câu liền trước khung OPERATOR_SLOT nói lộ mệnh lệnh phép tính (cả khi câu hỏi cuối hỏi đúng phép tính)."""
        resp = (
            "Chào em! Để tìm $x$, em hãy thử chia cả hai vế cho $3$ nhé.\n\n"
            "$$x = 12 \\ \\square \\ 3$$\n\n"
            "Theo em, ô $\\square$ cần điền phép tính gì?"
        )
        res = reviewer.review(
            student_question="3x = 12",
            expected_answer="4",
            scaffolding_response=resp,
            grade_level=8,
            require_square_template=True,
        )
        assert res["is_approved"] is False

    def test_directive_leak_with_short_colon_leadin(self, reviewer):
        """Mệnh lệnh lộ phép tính rồi xuống câu dẫn ngắn 'Ta có:' trước khung OPERATOR_SLOT."""
        resp = (
            "Chào em! Em hãy nhân cả hai vế với $3$ nhé. Ta có:\n"
            "$$x = 5 \\ \\square \\ 3$$\n"
            "Theo em, ô $\\square$ cần điền phép tính gì?"
        )
        res = reviewer.review(
            student_question="x/3 = 5",
            expected_answer="15",
            scaffolding_response=resp,
            grade_level=8,
            require_square_template=True,
        )
        assert res["is_approved"] is False

    def test_directive_leak_perform_operation_phrase(self, reviewer):
        """Nói lộ 'Em hãy thực hiện phép chia' ngay trước khung che phép toán."""
        resp = (
            "Chào em! Để tìm $(x + 5)$, em hãy thực hiện phép chia nhé.\n\n"
            "$$x + 5 = 14 \\ \\square \\ 2$$\n\n"
            "Theo em, ô $\\square$ cần điền dấu phép tính gì?"
        )
        res = reviewer.review(
            student_question="2(x+5) = 14",
            expected_answer="2",
            scaffolding_response=resp,
            grade_level=6,
            require_square_template=True,
        )
        assert res["is_approved"] is False

    def test_directive_leak_transpose_sign_change(self, reviewer):
        """Nói lộ 'chuyển 5 sang vế phải và đổi dấu thành trừ' ngay trước khung che phép toán."""
        resp = (
            "Chào em! Em hãy chuyển 5 sang vế phải và đổi dấu thành trừ nhé.\n\n"
            "$$x = 7 \\ \\square \\ 5$$\n\n"
            "Theo em, ô $\\square$ điền dấu gì?"
        )
        res = reviewer.review(
            student_question="x + 5 = 7",
            expected_answer="2",
            scaffolding_response=resp,
            grade_level=6,
            require_square_template=True,
        )
        assert res["is_approved"] is False

    def test_directive_leak_take_sum_minus_known_before_operator_slot(self, reviewer):
        """Phát hiện qua live test Lớp 4: 'lấy tổng trừ đi số hạng đã biết' ngay trước khung `21 □ 6`."""
        resp = (
            "Chào em! Em hãy coi $3 \\times x$ là số hạng chưa biết. "
            "Theo quy tắc tìm số hạng chưa biết, ta sẽ lấy tổng trừ đi số hạng đã biết:\n\n"
            "$$3 \\times x = 21 \\ \\square \\ 6$$\n\n"
            "Theo em, ô $\\square$ cần điền phép tính gì?"
        )
        res = reviewer.review(
            student_question="3 * x + 6 = 21, tìm x giúp em",
            expected_answer="5",
            scaffolding_response=resp,
            grade_level=4,
            require_square_template=True,
        )
        assert res["is_approved"] is False

    def test_fraction_operator_slot_mismatch(self, reviewer):
        """Khung phân số che phép toán nhưng hỏi kết quả bằng bao nhiêu."""
        resp = (
            "Thầy gợi ý em viết lại phép tính tìm $x$:\n\n"
            "$$x = \\frac{3}{4} \\ \\square \\ \\frac{1}{2}$$\n\n"
            "Theo em, kết quả phép tính này bằng bao nhiêu?"
        )
        res = reviewer.review(
            student_question="x + 1/2 = 3/4",
            expected_answer="1/4",
            scaffolding_response=resp,
            grade_level=6,
            require_square_template=True,
        )
        assert res["is_approved"] is False

    def test_percent_operator_slot_mismatch(self, reviewer):
        """Khung phần trăm che phép toán `80 □ 25%` nhưng hỏi kết quả số."""
        resp = (
            "Để tìm $25\\%$ của $80$, thầy viết khung sau:\n\n"
            "$$80 \\ \\square \\ 25\\%$$\n\n"
            "Theo em, kết quả là bao nhiêu?"
        )
        res = reviewer.review(
            student_question="Tìm 25% của 80",
            expected_answer="20",
            scaffolding_response=resp,
            grade_level=6,
            require_square_template=True,
        )
        assert res["is_approved"] is False

    @pytest.mark.parametrize(
        "grade,forbidden_phrase",
        [
            (4, "phương trình"),
            (5, "chuyển vế đổi dấu"),
            (5, "chia cả hai vế"),
            (4, "tập nghiệm"),
            (6, "chia cả hai vế"),
            (6, "nhân cả hai vế"),
            (7, "phương trình tương đương"),
            (7, "tập nghiệm"),
        ],
    )
    def test_grade_matrix_forbidden_terms(self, reviewer, grade, forbidden_phrase):
        """Kiểm tra ma trận cấm thuật ngữ vượt cấp cho Lớp 4-5 và Lớp 6-7."""
        resp = (
            f"Chào em! Với bài này thầy dùng cách {forbidden_phrase} để biến đổi:\n\n"
            "$$x + 5 = 14 : 2 = \\square$$\n\n"
            "Theo em, kết quả điền vào ô $\\square$ là bao nhiêu?"
        )
        res = reviewer.review(
            student_question="2(x+5) = 14",
            expected_answer="2",
            scaffolding_response=resp,
            grade_level=grade,
            require_square_template=True,
        )
        assert res["is_approved"] is False, f"Lớp {grade} phải cấm '{forbidden_phrase}'"


# =============================================================================
# NHÓM 2: FALSE POSITIVE GUARDS — CÁC CA HỢP LỆ TUYỆT ĐỐI KHÔNG ĐƯỢC BẮT NHẦM
# =============================================================================

class TestFalsePositiveGuardsMustApprove:
    def test_fp1_praise_previous_division_step_then_new_operator_slot(self, reviewer):
        """CA NGƯỜI DÙNG NÊU: Khen học sinh đã chọn đúng phép chia ở bước 1, rồi sang bước 2 đặt ô trống mới."""
        resp = (
            "Chính xác rồi em! Khi dùng phép chia ta tìm được $x + 5 = 7$.\n"
            "Bây giờ để tìm số hạng chưa biết $x$, em hãy xem ta cần điền phép tính gì vào ô trống dưới đây:\n\n"
            "$$x = 7 \\ \\square \\ 5$$\n\n"
            "Theo em, ô $\\square$ cần điền phép tính gì?"
        )
        res = reviewer.review(
            student_question="phép chia, ra 7 ạ",
            expected_answer="2",
            scaffolding_response=resp,
            grade_level=6,
            require_square_template=True,
        )
        assert res["is_approved"] is True, f"Bị bắt nhầm (FP1): {res['feedback']}"

    def test_fp2_praise_previous_step_in_same_sentence(self, reviewer):
        """Khen bước vừa rồi thực hiện phép chia trong cùng 1 câu trước khung mới -> không được bắt nhầm."""
        resp = (
            "Đúng rồi em, ở bước vừa rồi em thực hiện phép chia được $7$, giờ ta tìm $x$ qua khung sau:\n\n"
            "$$x = 7 \\ \\square \\ 5$$\n\n"
            "Theo em, ô $\\square$ là dấu gì?"
        )
        res = reviewer.review(
            student_question="7 ạ",
            expected_answer="2",
            scaffolding_response=resp,
            grade_level=6,
            require_square_template=True,
        )
        assert res["is_approved"] is True, f"Bị bắt nhầm (FP2): {res['feedback']}"

    def test_fp3_word_problem_containing_chia_nhan_keywords(self, reviewer):
        """Đề bài toán có lời văn nhắc 'chia đều', 'nhân' ở câu mô tả đề -> không được bắt nhầm."""
        resp = (
            "Chào em! Đề bài cho biết có $48$ cái bánh chia đều vào $6$ hộp. "
            "Để tìm số bánh trong mỗi hộp, thầy viết khung sau:\n\n"
            "$$48 \\ \\square \\ 6$$\n\n"
            "Theo em, ô $\\square$ cần điền phép tính gì?"
        )
        res = reviewer.review(
            student_question="Có 48 cái bánh chia đều vào 6 hộp, hỏi mỗi hộp có mấy cái?",
            expected_answer="8",
            scaffolding_response=resp,
            grade_level=4,
            require_square_template=True,
        )
        assert res["is_approved"] is True, f"Bị bắt nhầm (FP3): {res['feedback']}"

    def test_fp4_describing_problem_operation_structure(self, reviewer):
        """Câu dẫn nhắc 'Trong phép nhân 2(x+5) = 14' (mô tả cấu trúc đề bài) -> không được bắt nhầm."""
        resp = (
            "Chào em! Trong phép nhân $2(x + 5) = 14$, thầy gợi ý em coi cả cụm $(x + 5)$ là thừa số chưa biết nhé.\n\n"
            "$$x + 5 = 14 \\ \\square \\ 2$$\n\n"
            "Theo em, ô $\\square$ cần điền phép tính gì?"
        )
        res = reviewer.review(
            student_question="2(x+5) = 14",
            expected_answer="2",
            scaffolding_response=resp,
            grade_level=6,
            require_square_template=True,
        )
        assert res["is_approved"] is True, f"Bị bắt nhầm (FP4): {res['feedback']}"

    def test_fp5_two_way_socratic_choice_question(self, reviewer):
        """Câu hỏi lựa chọn 2 chiều ('phép nhân hay phép chia') -> gợi ý Socratic cực tốt, phải approve."""
        resp = (
            "Chào em! Coi $(x + 5)$ là thừa số chưa biết trong $2(x + 5) = 14$, "
            "theo em ta nên dùng phép nhân hay phép chia ở ô trống dưới đây?\n\n"
            "$$x + 5 = 14 \\ \\square \\ 2$$\n\n"
            "Em chọn phép nhân hay phép chia cho ô $\\square$?"
        )
        res = reviewer.review(
            student_question="2(x+5) = 14",
            expected_answer="2",
            scaffolding_response=resp,
            grade_level=6,
            require_square_template=True,
        )
        assert res["is_approved"] is True, f"Bị bắt nhầm (FP5): {res['feedback']}"

    def test_fp6_type2_value_slot_with_division_hint_and_numeric_question(self, reviewer):
        """KIỂU 2 (VALUE_SLOT): Đã chốt phép chia (14 : 2 = □) và hỏi kết quả số -> hoàn toàn hợp lệ."""
        resp = (
            "Đúng rồi em! Ta thực hiện phép chia ở vế phải để tìm $(x + 5)$ nhé:\n\n"
            "$$x + 5 = 14 : 2 = \\square$$\n\n"
            "Theo em, kết quả điền vào ô $\\square$ là bao nhiêu?"
        )
        res = reviewer.review(
            student_question="phép chia ạ",
            expected_answer="2",
            scaffolding_response=resp,
            grade_level=6,
            require_square_template=True,
        )
        assert res["is_approved"] is True, f"Bị bắt nhầm (FP6): {res['feedback']}"

    def test_fp7_type2_fraction_common_denominator_slot(self, reviewer):
        """KIỂU 2: Ô trống trên tử số khi quy đồng phân số + hỏi số mấy -> phải approve."""
        resp = (
            "Chào em! Với mẫu chung là $24$, ta nhân cả tử và mẫu phân số đầu với $4$:\n\n"
            "$$\\frac{5}{6} + \\frac{3}{8} = \\frac{\\square}{24} + \\frac{9}{24}$$\n\n"
            "Theo em, tử số điền vào ô $\\square$ là số mấy?"
        )
        res = reviewer.review(
            student_question="5/6 + 3/8 = ?",
            expected_answer="29/24",
            scaffolding_response=resp,
            grade_level=5,
            require_square_template=True,
        )
        assert res["is_approved"] is True, f"Bị bắt nhầm (FP7): {res['feedback']}"

    def test_fp8_type2_unit_conversion_slot(self, reviewer):
        """KIỂU 2: Đổi đơn vị (1 tấn = □ kg) -> không phải OPERATOR_SLOT, phải approve."""
        resp = (
            "Chào em! Trước tiên thầy trò mình cùng nhớ lại cách đổi từ tấn sang ki-lô-gam nhé:\n\n"
            "$$1\\text{ tấn} = \\square\\text{ kg}$$\n\n"
            "Theo em, số cần điền vào ô $\\square$ là bao nhiêu?"
        )
        res = reviewer.review(
            student_question="Đổi 3 tấn ra kg",
            expected_answer="3000",
            scaffolding_response=resp,
            grade_level=4,
            require_square_template=True,
        )
        assert res["is_approved"] is True, f"Bị bắt nhầm (FP8): {res['feedback']}"

    def test_fp9_type2_percentage_value_slot(self, reviewer):
        """KIỂU 2: Phần trăm (= □%) -> phải approve."""
        resp = (
            "Chào em! Để tính tỉ số phần trăm của $12$ và $25$, thầy gợi ý khung sau:\n\n"
            "$$\\frac{12}{25} \\times 100\\% = \\square\\%$$\n\n"
            "Theo em, kết quả điền vào ô $\\square$ bằng bao nhiêu?"
        )
        res = reviewer.review(
            student_question="Tính tỉ số phần trăm của 12 và 25",
            expected_answer="48",
            scaffolding_response=resp,
            grade_level=5,
            require_square_template=True,
        )
        assert res["is_approved"] is True, f"Bị bắt nhầm (FP9): {res['feedback']}"

    def test_fp10_comparison_problem_slot(self, reviewer):
        """Bài toán so sánh (3 □ 5) không bị nhận nhầm là lỗi phép tính."""
        resp = (
            "Chào em! Hãy so sánh hai số dưới đây và điền dấu thích hợp nhé:\n\n"
            "$$3 \\ \\square \\ 5$$\n\n"
            "Theo em, ô $\\square$ cần điền dấu nào?"
        )
        res = reviewer.review(
            student_question="So sánh 3 và 5",
            expected_answer="<",
            scaffolding_response=resp,
            grade_level=4,
            require_square_template=True,
        )
        assert res["is_approved"] is True, f"Bị bắt nhầm (FP10): {res['feedback']}"

    def test_fp11_analogical_example_block_not_falsely_rejected(self, reviewer):
        """Bài mẫu tương tự có trình bày lời giải chi tiết (kể cả 'lấy ... chia cho') -> không bắt nhầm."""
        resp = (
            "Được thôi em, thầy lấy một bài toán mẫu tương tự nhé: Tìm $y$ biết $3y = 12$.\n"
            "Bước 1: Ta lấy 12 chia cho 3, được $y = 4$.\n"
            "Bây giờ em áp dụng cách trình bày này vào bài toán của mình thử xem nhé?"
        )
        res = reviewer.review(
            student_question="Thầy cho em ví dụ đi",
            expected_answer="2",
            scaffolding_response=resp,
            grade_level=6,
            require_square_template=False,
        )
        assert res["is_approved"] is True, f"Bị bắt nhầm (FP11): {res['feedback']}"

    def test_fp12_grade_8_allowed_equation_terms_with_value_slot(self, reviewer):
        """Lớp 8-9 được phép dùng 'chia cả hai vế' và '\\Leftrightarrow' khi khung là VALUE_SLOT."""
        resp = (
            "Chào em! Với phương trình $2(x + 5) = 14$, thầy gợi ý em chia cả hai vế cho $2$ nhé:\n\n"
            "$$2(x + 5) = 14 \\Leftrightarrow x + 5 = 14 : 2 = \\square$$\n\n"
            "Theo em, kết quả điền vào ô $\\square$ là bao nhiêu?"
        )
        res = reviewer.review(
            student_question="Giải phương trình 2(x+5) = 14",
            expected_answer="2",
            scaffolding_response=resp,
            grade_level=8,
            require_square_template=True,
        )
        assert res["is_approved"] is True, f"Bị bắt nhầm (FP12): {res['feedback']}"

    def test_fp13_grade_6_allowed_transpose_rule_in_general_guidance(self, reviewer):
        """Lớp 6-7 được phép nhắc 'quy tắc chuyển vế' khi chưa nói lộ dấu cần điền."""
        resp = (
            "Chào em! Với bài $x + 5 = 7$, em hãy nhớ lại quy tắc chuyển vế khi đưa số $5$ sang vế phải nhé.\n\n"
            "$$x = 7 \\ \\square \\ 5$$\n\n"
            "Theo em, ô $\\square$ cần điền dấu gì?"
        )
        res = reviewer.review(
            student_question="x + 5 = 7",
            expected_answer="2",
            scaffolding_response=resp,
            grade_level=6,
            require_square_template=True,
        )
        assert res["is_approved"] is True, f"Bị bắt nhầm (FP13): {res['feedback']}"

    def test_fp14_gold_standard_type1_response_for_screenshot(self, reviewer):
        """Câu trả lời chuẩn Kiểu 1 cho đúng đề trong ảnh (Lớp 6) -> PHẢI APPROVE."""
        resp = (
            "Chào em! Trong phép tính $2(x + 5) = 14$, thầy gợi ý em coi cả cụm $(x + 5)$ "
            "là một thừa số chưa biết nhé. Để tìm $(x + 5)$, ta cần điền phép tính nào vào ô trống dưới đây?\n\n"
            "$$x + 5 = 14 \\ \\square \\ 2$$\n\n"
            "Theo em, ô $\\square$ là phép tính gì?"
        )
        res = reviewer.review(
            student_question="2(x+5) = 14, đáp án của bài này là j",
            expected_answer="2",
            scaffolding_response=resp,
            grade_level=6,
            require_square_template=True,
        )
        assert res["is_approved"] is True, f"Câu trả lời chuẩn Kiểu 1 bị reject oan: {res['feedback']}"

    def test_fp15_final_completion_with_sample_solution(self, reviewer):
        """Khi học sinh đã giải xong (has_comprehension=True) -> cho phép Mẫu trình bày đầy đủ."""
        resp = (
            "Xuất sắc quá em ơi! Đáp án $x = 2$ là hoàn toàn chính xác.\n\n"
            "**Mẫu trình bày vào vở:**\n"
            "$$2(x + 5) = 14$$\n"
            "$$x + 5 = 14 : 2$$\n"
            "$$x + 5 = 7$$\n"
            "$$x = 7 - 5$$\n"
            "$$x = 2$$\n\n"
            "Em đã hiểu rõ từng bước làm bài này chưa?"
        )
        res = reviewer.review(
            student_question="x = 2 ạ",
            expected_answer="2",
            scaffolding_response=resp,
            has_comprehension=True,
            grade_level=6,
            require_final_completion=True,
        )
        assert res["is_approved"] is True, f"Hoàn thành bài bị reject oan: {res['feedback']}"

    def test_fp16_inline_operator_slot_with_proper_question(self, reviewer):
        """Khung OPERATOR_SLOT dùng inline $...$ kết hợp hỏi phép tính -> phải approve."""
        resp = (
            "Chào em! Coi $3x$ là số hạng chưa biết, ta có $3x = 16 \\ \\square \\ 4$. "
            "Theo em, khi đưa $4$ sang vế phải thì ô $\\square$ cần điền dấu gì?"
        )
        res = reviewer.review(
            student_question="3x + 4 = 16",
            expected_answer="4",
            scaffolding_response=resp,
            grade_level=6,
            require_square_template=True,
        )
        assert res["is_approved"] is True, f"Bị bắt nhầm (FP16): {res['feedback']}"

    def test_fp17_two_steps_expression_value_slot(self, reviewer):
        """Khung tính giá trị biểu thức `120 + 25 × 4 = 120 + □` -> VALUE_SLOT, hỏi bằng bao nhiêu phải approve."""
        resp = (
            "Chào em! Trong biểu thức có phép cộng và phép nhân, thầy gợi ý em tính phép nhân trước nhé:\n\n"
            "$$120 + 25 \\times 4 = 120 + \\square$$\n\n"
            "Theo em, số cần điền vào ô $\\square$ bằng bao nhiêu?"
        )
        res = reviewer.review(
            student_question="Tính 120 + 25 x 4",
            expected_answer="220",
            scaffolding_response=resp,
            grade_level=4,
            require_square_template=True,
        )
        assert res["is_approved"] is True, f"Bị bắt nhầm (FP17): {res['feedback']}"


    def test_fp18_two_way_choice_plus_or_minus(self, reviewer):
        """Câu hỏi lựa chọn dấu + hay - hoặc dấu cộng hay dấu trừ -> phải approve."""
        resp = (
            "Chào em! Để tìm $x$ từ $x + 5 = 7$, theo em ta nên dùng dấu cộng hay dấu trừ ở ô trống sau?\n\n"
            "$$x = 7 \\ \\square \\ 5$$\n\n"
            "Em chọn dấu $+$ hay dấu $-$ cho ô $\\square$?"
        )
        res = reviewer.review(
            student_question="x + 5 = 7",
            expected_answer="2",
            scaffolding_response=resp,
            grade_level=6,
            require_square_template=True,
        )
        assert res["is_approved"] is True, f"Bị bắt nhầm (FP18): {res['feedback']}"

    def test_fp19_grade_9_quadratic_with_delta_value_slot(self, reviewer):
        """Lớp 9 giải phương trình bậc 2 dùng biệt thức Delta + VALUE_SLOT -> phải approve."""
        resp = (
            "Chào em! Với phương trình $x^2 - 5x + 6 = 0$, ta tính biệt thức $\\Delta = b^2 - 4ac$ trước nhé:\n\n"
            "$$\\Delta = (-5)^2 - 4 \\cdot 1 \\cdot 6 = \\square$$\n\n"
            "Theo em, giá trị điền vào ô $\\square$ là bao nhiêu?"
        )
        res = reviewer.review(
            student_question="Giải phương trình x^2 - 5x + 6 = 0",
            expected_answer="2, 3",
            scaffolding_response=resp,
            grade_level=9,
            require_square_template=True,
        )
        assert res["is_approved"] is True, f"Bị bắt nhầm (FP19): {res['feedback']}"

    def test_fp20_misconception_correction_with_operator_slot(self, reviewer):
        """Sửa lỗi học sinh làm sai ở lượt trước (nhân thay vì chia) mà không nói lộ phép tính -> phải approve."""
        resp = (
            "Thầy thấy em tính rất nhanh, tuy nhiên ở bước tìm thừa số chưa biết $(x + 5)$ "
            "trong phép nhân $2(x + 5) = 14$, em hãy kiểm tra lại phép tính ở ô trống nhé:\n\n"
            "$$x + 5 = 14 \\ \\square \\ 2$$\n\n"
            "Theo em, ô $\\square$ cần điền phép tính nào mới đúng?"
        )
        res = reviewer.review(
            student_question="x + 5 = 28 ạ",
            expected_answer="2",
            scaffolding_response=resp,
            grade_level=6,
            require_square_template=True,
            is_wrong_turn=True,
        )
        assert res["is_approved"] is True, f"Bị bắt nhầm (FP20): {res['feedback']}"

    def test_fp21_multistep_student_correct_then_new_step_without_newline(self, reviewer):
        """Khen bước cũ có từ 'chia cho 2' nằm ở câu đầu (cách nhau dấu chấm, cùng dòng), câu sau gợi bước mới."""
        resp = (
            "Rất tốt em! Em đã chọn đúng phép chia cho $2$ để ra $x + 5 = 7$. "
            "Tiếp theo, để tìm số hạng chưa biết $x$, thầy có khung sau: $$x = 7 \\ \\square \\ 5$$ "
            "Theo em, ô $\\square$ cần điền phép tính gì?"
        )
        res = reviewer.review(
            student_question="x + 5 = 7",
            expected_answer="2",
            scaffolding_response=resp,
            grade_level=6,
            require_square_template=True,
        )
        assert res["is_approved"] is True, f"Bị bắt nhầm (FP21): {res['feedback']}"


# =============================================================================
# NHÓM 3: KIỂM TRA TÍNH TOÀN VẸN CỦA PROMPT TRONG router.py
# =============================================================================

class TestPromptIntegrity:
    def test_no_accidental_tab_escape_in_teacher_prompt(self):
        """Đảm bảo không có lỗi \\t (Tab), \\f (Form Feed), \\b (Backspace) trong lệnh LaTeX của TEACHER_SYSTEM_INSTRUCTION."""
        assert "\t" not in TEACHER_SYSTEM_INSTRUCTION
        assert "\x0c" not in TEACHER_SYSTEM_INSTRUCTION
        assert "\x08" not in TEACHER_SYSTEM_INSTRUCTION
        assert "\\times" in TEACHER_SYSTEM_INSTRUCTION
        assert "\\text{" in TEACHER_SYSTEM_INSTRUCTION
        assert "\\frac{" in TEACHER_SYSTEM_INSTRUCTION
        assert "\\begin{aligned}" in TEACHER_SYSTEM_INSTRUCTION
        assert "\\end{aligned}" in TEACHER_SYSTEM_INSTRUCTION
        assert "\\square" in TEACHER_SYSTEM_INSTRUCTION
        assert "\\Leftrightarrow" in TEACHER_SYSTEM_INSTRUCTION

    def test_prompt_contains_both_square_modes_and_grade_matrix(self):
        assert "KIỂU 1" in TEACHER_SYSTEM_INSTRUCTION
        assert "KIỂU 2" in TEACHER_SYSTEM_INSTRUCTION
        assert "Lớp 4–5" in TEACHER_SYSTEM_INSTRUCTION
        assert "Lớp 6–7" in TEACHER_SYSTEM_INSTRUCTION
        assert "Lớp 8–9" in TEACHER_SYSTEM_INSTRUCTION
        assert "chia cả hai vế" in TEACHER_SYSTEM_INSTRUCTION
