"""Use the BBS language preference for bound form labels and errors."""

from copy import copy

from flask_wtf import FlaskForm

from ..features.i18n import FormTranslations, translate


class LocalizedForm(FlaskForm):
    class Meta(FlaskForm.Meta):
        def get_translations(self, form):
            return FormTranslations()

    label_keys = {}
    message_keys = {'Invalid email address.': 'validation.email'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self:
            label_key = self.label_keys.get(field.name)
            if label_key:
                field.label.text = translate(label_key, field.label.text)

            # WTForms shares the validators on unbound fields across requests.
            for index, validator in enumerate(field.validators):
                message = getattr(validator, 'message', None)
                message_key = self.message_keys.get(message)
                if message_key:
                    bound_validator = copy(validator)
                    bound_validator.message = translate(message_key, message)
                    field.validators = list(field.validators)
                    field.validators[index] = bound_validator
