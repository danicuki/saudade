from contacts import identity


def test_a_plus_address_with_a_random_token_is_a_service_reply_address():
    assert identity.is_machine("buzz+z13zc1bpguuiitlj404cefo4ykeuzr3y2ww0k@gmail.example")
    assert identity.is_machine("reply+ABCD1234EFGH5678IJKL9012@reply.github.example")


def test_a_personal_plus_alias_is_still_the_person():
    assert not identity.is_machine("ana+news@exemplo.example")
    assert not identity.is_machine("ana+newsletter2024@exemplo.example")
    assert not identity.is_machine("ana.lima@exemplo.example")


def test_a_no_reply_address_with_an_underscore_is_a_program():
    for local in ("no_reply", "do_not_reply", "nao_responda", "non_rispondere", "no_responder", "mailer_daemon"):
        assert identity.is_machine(f"{local}@email.servico.example"), local
    assert not identity.is_machine("ana_lima@exemplo.example")
