// Match communications.contact_fields for both role contacts and other contacts.
export function validSupplierPhone(value) {
  const phone=value.normalize('NFKC').trim().replace(/[–—−]/g,'-');
  let main=phone.replace(/ *(?:转(?:分机)?|分机|ext(?:ension)?\.?|x|#) *[:.]? *[0-9]{1,6}$/i,'');
  if(main===phone)main=main.replace(/ *\([0-9]{1,6}\)$/,'');
  if(main===phone)main=main.replace(/^((?:\(?(?:\+|00)?86\)?[ -]?)?\(?0?[1-9][0-9]{1,2}\)?[ -](?:[0-9]{7,8}|[0-9]{3,4}-[0-9]{4}))-[0-9]{1,6}$/,'$1');
  if(!/^\+?[0-9(][0-9()+ .-]*[0-9]$/.test(main)||/[-.] *[-.]/.test(main))return false;
  if(/[()]/.test(main)&&!/^[^()]*\(\+?[0-9]{1,5}\)[^()]+$/.test(main))return false;
  let number=main.replace(/[() .-]/g,'');
  if(number.slice(1).includes('+'))return false;
  const international=/^(\+|00)/.test(number);
  if(international){
    number=number.replace(/^(\+|00)/,'');
    if(!/^[1-9][0-9]{6,14}$/.test(number))return false;
    if(!number.startsWith('86'))return new Set(number).size>1;
  }
  const chinaCode=number.startsWith('86')&&(international||number.length>11);
  if(chinaCode)number=number.slice(2);
  if(/^1[3-9][0-9]{9}$/.test(number))return true;
  if(!chinaCode&&/^[48]00[0-9]{7}$/.test(number))return new Set(number.slice(3)).size>1;
  if(!chinaCode&&/^[2-9][0-9]{6,7}$/.test(number))return new Set(number).size>1;
  if(!chinaCode&&!number.startsWith('0'))return false;
  return /^0?(?:10|[2-9][0-9]{1,2})[0-9]{7,8}$/.test(number);
}

export function validSupplierEmail(value) {
  const parts=value.trim().split('@');
  if(parts.length!==2||parts[0].length>64||!parts[0].split('.').every(part=>/^[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+$/.test(part)))return false;
  const labels=parts[1].split('.');
  return labels.length>=2&&labels.every(part=>/^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$/.test(part))
    &&/^(?:[a-z]{2,63}|xn--[a-z0-9-]+)$/i.test(labels[labels.length-1]);
}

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
