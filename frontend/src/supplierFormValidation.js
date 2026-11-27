// Browsers choose built-in validation messages using the browser's own language.
function englishValidationMessage(input) {
  const v=input.validity;
  if(v.valueMissing) {
    if(input.type==='file')return 'Choose a file.';
    if(input.tagName==='SELECT'||input.type==='radio')return 'Select an option.';
    if(input.type==='checkbox')return 'Select this checkbox to continue.';
    return 'Fill in this field.';
  }
  if(v.typeMismatch)return input.type==='email'?'Enter a valid email address.':'Enter a valid web address.';
  if(v.badInput)return input.type==='number'?'Enter a number.':'Enter a valid value.';
  if(v.rangeUnderflow)return 'Enter a value of '+input.min+' or greater.';
  if(v.rangeOverflow)return 'Enter a value of '+input.max+' or less.';
  if(v.tooShort)return 'Enter at least '+input.minLength+' characters.';
  if(v.tooLong)return 'Enter no more than '+input.maxLength+' characters.';
  if(v.patternMismatch)return 'Use the format required for this field.';
  if(v.stepMismatch)return input.step?'Enter a value in increments of '+input.step+'.':'Enter a value in the permitted increments.';
  return '';
}

export function enableEnglishValidation() {
  function clear(input) {
    const own=input.dataset?.supplierValidity;
    if(!own)return;
    if(!input.willValidate||input.validationMessage===own)input.setCustomValidity('');
    delete input.dataset.supplierValidity;
  }
  function changed(event){clear(event.target);}
  function beforeSubmit(event) {
    const button=event.target.closest?.('button,input[type="submit"],input[type="image"]');
    if(event.type==='keydown'&&event.key!=='Enter')return;
    if(event.type==='click'&&button?.type!=='submit'&&button?.type!=='image')return;
    const form=button?.form||event.target.form;
    form?.querySelectorAll('[data-supplier-validity]').forEach(clear);
  }
  function invalid(event) {
    const input=event.target;
    if(!input.validity||typeof input.setCustomValidity!=='function')return;
    clear(input);
    if(input.validity.customError)return;
    const message=englishValidationMessage(input);
    if(message){input.setCustomValidity(message);input.dataset.supplierValidity=message;}
  }
  document.addEventListener('invalid',invalid,true);
  document.addEventListener('input',changed,true);
  document.addEventListener('change',changed,true);
  document.addEventListener('click',beforeSubmit,true);
  document.addEventListener('keydown',beforeSubmit,true);
  return ()=>{
    document.removeEventListener('invalid',invalid,true);
    document.removeEventListener('input',changed,true);
    document.removeEventListener('change',changed,true);
    document.removeEventListener('click',beforeSubmit,true);
    document.removeEventListener('keydown',beforeSubmit,true);
    document.querySelectorAll('[data-supplier-validity]').forEach(clear);
  };
}
