import re
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

STATUSES = [
    'A revisar', 'Cliente ativo', 'Cliente inativo', 'Proposta enviada, sem retorno confirmado',
    'Em negociação', 'Prospect novo', 'Contato a validar', 'Pendência financeira ou documental',
    'Não prospectar',
]
VALIDATIONS = [
    'A validar', 'Confirmado pela equipe', 'Antigo', 'Genérico', 'Duvidoso', 'Falha de entrega',
    'Não encontrado',
]
PROPOSAL_STATUSES = ['Enviada', 'Aprovada', 'Recusada', 'Expirada', 'A confirmar']
INTERACTION_KINDS = ['Contato feito', 'Retorno recebido', 'Nota interna']
_EMAIL_ATOM = r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+"
_DOMAIN_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
EMAIL_RE = re.compile(rf"{_EMAIL_ATOM}(?:\.{_EMAIL_ATOM})*@(?:{_DOMAIN_LABEL}\.)+[A-Za-z]{{2,63}}")


def today() -> date:
    return datetime.now(ZoneInfo('America/Sao_Paulo')).date()


def utc_timestamp() -> str:
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def validate_date(value: str, label: str = 'Data') -> str:
    if value:
        try:
            parsed = date.fromisoformat(value)
            if parsed.isoformat() != value:
                raise ValueError()
        except ValueError:
            raise ValueError(f'{label}: informe uma data válida.')
    return value


def money(value: str) -> int | None:
    if not value.strip():
        return None
    value = value.strip().replace('R$', '').replace(' ', '')
    if ',' in value:
        value = value.replace('.', '').replace(',', '.')
    try:
        amount = Decimal(value)
        if (
            not amount.is_finite()
            or not 0 <= amount <= Decimal('999999999999')
            or amount.as_tuple().exponent < -2
        ):
            raise ValueError()
        return int(amount * 100)
    except (InvalidOperation, ValueError):
        raise ValueError('Valor: informe um número positivo com até duas casas decimais, como 1250,50.')


def extract_emails(value: str) -> list[str]:
    found = []
    seen = set()
    # Match complete tokens: matching substrings could fabricate a different address
    # from an unsupported Unicode local part (joão@... must never become o@...).
    for email in re.split(r'[;,\s<>]+', value):
        email = re.sub(r'^mailto:', '', email, flags=re.IGNORECASE)
        normalized = email.lower()
        if EMAIL_RE.fullmatch(email) and normalized not in seen:
            found.append(email)
            seen.add(normalized)
    return found


def warnings_for(email: str = '', notes: str = '', validation: str = 'A validar') -> list[str]:
    text = (notes + ' ' + validation).lower()
    warnings = []
    if not email:
        warnings.append('E-mail não encontrado ou não informado')
    elif not EMAIL_RE.fullmatch(email):
        warnings.append('Formato de e-mail duvidoso')
    if 'antig' in text or 'desatualiz' in text:
        warnings.append('Indício no texto: contato antigo — conferir')
    mailbox = email.split('@', 1)[0].lower()
    generic_mailboxes = ('contato', 'comercial', 'vendas', 'info', 'financeiro', 'atendimento', 'sac')
    if any(word in text for word in ('genérico', 'generico')) or mailbox in generic_mailboxes:
        warnings.append('Endereço genérico — confirmar destinatário')
    if any(word in text for word in ['duvidos', 'duvidoso', 'incerto']):
        warnings.append('Contato duvidoso — conferir')
    if any(word in text for word in ['falha', 'bounce', 'devolvido', 'não entregue', 'nao entregue']):
        warnings.append('Falha de entrega mencionada — conferir')
    if validation == 'A validar':
        warnings.append('Contato ainda não validado pela equipe')
    return warnings
