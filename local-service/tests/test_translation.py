from nimdaydu.translation import LlamaTranslator, PriceContext, normalize_terms, normalize_unit_cost, price_readings
import re


class Response:
    def __init__(self, text):
        self.text = text

    def raise_for_status(self):
        pass

    def json(self):
        return {'choices': [{'message': {'content': self.text}}]}


class Client:
    def __init__(self):
        self.requests = []

    def post(self, url, json):
        self.requests.append(json)
        return Response('  我们先检查代码。 ')


class Process:
    def poll(self):
        return None


def test_hy_mt_prompt_normalizes_terms_and_returns_trimmed_chinese():
    translator = LlamaTranslator.__new__(LlamaTranslator)
    translator.client, translator.process, translator.port = Client(), Process(), 1
    translator.terms = [(re.compile(r'(?<!\w)discord(?!\w)', re.IGNORECASE), 'Discord')]
    assert translator.translate('let us check discord first.') == '我们先检查代码。'
    request = translator.client.requests[0]
    assert request['messages'] == [{'role': 'user', 'content': translator.PROMPT.format(text='let us check Discord first.')}]
    assert request['temperature'] == 0
    assert normalize_terms(translator.terms, 'DISCORD') == 'Discord'


def test_spoken_price_context_is_recent_and_only_for_ambiguous_amounts():
    context = PriceContext()
    assert not context.for_caption({'text': 'The selling price is €25.', 'start': 1, 'end': 3})
    assert not context.for_caption({'text': 'Meet at twelve fifty.', 'start': 4, 'end': 5})
    phrase = 'Unit cost should be below twelve fifty euros.'
    assert context.for_caption({'text': phrase, 'start': 7, 'end': 9}) == 'The selling price is €25.'
    assert not context.for_caption({'text': phrase, 'start': 75, 'end': 76})
    assert price_readings('The fare is two forty-five dollars.') == ('two forty-five dollars', '2.45', '245')
    assert price_readings('The quote is 12,50 euros.') is None
    assert price_readings('Tickets range from 12-50 euros.') is None


def test_preview_cannot_supply_or_evict_a_settled_price():
    context = PriceContext()
    cost = 'Production costs must be below twelve fifty euros.'
    price = 'Our retail price is €25.'
    context.for_preview(price, 1, False)
    assert context.for_preview(cost, 2, False) is None
    context.for_caption({'text': price, 'start': 1, 'end': 2})
    for _ in range(10):
        context.for_preview('Our new selling price is €5.', 3, True)
    assert context.for_preview(cost, 4, False) == price
    assert context.for_preview(cost, 63, False) is None
    digits = 'Production cost should be less than 1250 euro.'
    assert context.for_preview(digits, 4, False) is None
    assert context.for_preview(digits, 4, True) == ''
    assert normalize_unit_cost(digits, price) == digits


def test_price_reference_keeps_its_value_when_the_label_was_a_previous_row():
    context = PriceContext()
    for text, start, end in [('Our retail price is…', 0, 1), ('about €25.', 1, 3),
                             ('Last year our profit was 50 million euros.', 6, 8)]:
        context.for_caption({'text': text, 'start': start, 'end': end})
    assert context.for_caption({'text': 'Production costs must be below twelve fifty euros.', 'start': 15, 'end': 18}) == 'Our retail price is about €25.'


def test_price_label_split_across_adjacent_captions_applies_to_preview_and_final():
    cost = 'Production cost should be less than twelve fifty euro.'
    for start, expected in [(73.71, 'selling price is supposed to be €25.'), (76, '')]:
        prices = PriceContext()
        prices.for_caption({'text': 'Um, selling…', 'start': 72.53, 'end': 73.65, 'incomplete': True})
        prices.for_caption({'text': 'price is supposed to be €25.', 'start': start, 'end': start + 1})
        prices.for_caption({'text': 'The profit aim is fifty million euro.', 'start': 78, 'end': 81})
        assert prices.for_preview(cost, 85, False) == (expected or None)
        assert prices.for_caption({'text': cost, 'start': 85, 'end': 94}) == expected


def test_cost_ceiling_requires_a_comparable_retail_price_in_the_same_currency():
    cost = 'Unit cost should be below twelve fifty euros.'
    assert normalize_unit_cost(cost, 'The retail price is €25.') == 'Unit cost should be below 12.50 euros.'
    for other in ['Retail price is $25.', 'Profit was €25 million.', 'Retail price is €25 million.', 'Retail price is €1,400.', 'The retail price is €20 or €35.']:
        assert normalize_unit_cost(cost, other) == cost
    lunch = 'The lunch costs twelve fifty euros.'
    assert normalize_unit_cost(lunch, 'The laptop retail price is €25.') == lunch
