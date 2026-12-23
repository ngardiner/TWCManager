$(document).ready(function() {
  $("#TeslaAPICommand").change(function () {

      if (this.value == "setChargeRate") {
        $("#TeslaAPIParams").val('{ "charge_rate": 5 }');
      }
      if (this.value == "wakeVehicle") {
        $("#TeslaAPIParams").val("{}");
      }
    });

  $("#sendTeslaAPICommand").click(function(e) {
    e.preventDefault();
    $.ajax({
      type: "POST",
      url: "/api/sendTeslaAPICommand",
      data: JSON.stringify({
        commandName: $("#TeslaAPICommand").val(),
        parameters: $("#TeslaAPIParams").val(),
        vehicleVIN: $("#TeslaAPIVehicle").val()
      }),
    });
  });
});

