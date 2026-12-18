const lagosHour=new Intl.DateTimeFormat('en-GB',{timeZone:'Africa/Lagos',hour:'numeric',hourCycle:'h23'});
export function timeGreeting(date=new Date()){
 const hour=Number(lagosHour.format(date));
 return hour<12?'Good morning':hour<17?'Good afternoon':'Good evening';
}
