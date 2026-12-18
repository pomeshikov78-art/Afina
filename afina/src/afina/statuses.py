"""Единый реестр доменных статусов и правила переходов (R-07).

Статусы — данные, а не произвольные строки: API принимает только значения
из реестра и двигает сущность строго на следующий шаг. Это защищает от
«перескока» через обязательные проверки (устранение → проверка → согласование)
и делает аудит/отчёты однозначными.
"""

VERSION = "1.0.0"

ZAM_STATES = ["Предложено", "Устранено", "Проверено", "Согласовано", "Закрыто"]
CHANGE_STATES = ["Предложено", "Внесено", "Проверено", "Утверждено"]
NOTIFICATION_STATES = ["Создано", "В очереди", "Доставлено", "Просмотрено",
                       "Подтверждено", "Исполнено", "Закрыто"]
VT_STAGE_STATES = ["Открыт", "Материалы готовы", "Закрыт решением комиссии"]
VT_TEST_APPROVAL = ["Не согласован", "Согласовано"]


def next_state(flow, current, requested=None):
    """Вернуть (следующий_статус, ошибка) для линейного workflow.

    ``requested`` — явно запрошенный статус. Разрешён только следующий шаг
    (или текущий — идемпотентный повтор). Произвольный ``to`` отклоняется.
    """
    states = list(flow)
    if not states:
        return None, "пустой workflow"
    if current not in states:
        # Старые/битые записи: начинаем с первого шага, но не даём прыгнуть.
        current = states[0]
    idx = states.index(current)
    nxt = states[min(idx + 1, len(states) - 1)]
    if requested is None:
        return nxt, None
    if requested == current:
        return current, None
    if requested not in states:
        return None, f"недопустимый статус «{requested}»; разрешены: {states}"
    if requested != nxt:
        return None, (f"переход «{current}» → «{requested}» запрещён: "
                      f"следующий шаг — «{nxt}» (перескакивать статусы нельзя)")
    return nxt, None
