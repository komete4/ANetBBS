"""Use the web catalogue for stock admin form labels and validators."""

from copy import copy

from flask_wtf import FlaskForm

from ..features.i18n import FormTranslations, translate


class LocalizedAdminForm(FlaskForm):
    class Meta(FlaskForm.Meta):
        def get_translations(self, form):
            return FormTranslations()

    translation_scope = ''
    stock_choices = ()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self:
            prefix = f'gks.admin.form.{self.translation_scope}.{field.name}'
            field.label.text = translate(prefix, field.label.text)
            if field.description:
                field.description = translate(f'{prefix}.help', field.description)
            if field.name in self.stock_choices:
                field.choices = [
                    (value, translate(f'{prefix}.{value}', label))
                    for value, label in field.choices
                ]
            # Validators can be shared across bound forms. Change only the
            # local copy so an English request after a Spanish one stays English.
            validators = list(field.validators)
            for index, validator in enumerate(field.validators):
                message = getattr(validator, 'message', None)
                if message is None:
                    continue
                translated = translate(f'{prefix}.invalid', message)
                if translated != message:
                    validators[index] = copy(validator)
                    validators[index].message = translated
            field.validators = validators
